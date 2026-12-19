"""Pre-flight reuse manifest rule tables (Skills, Shared Kits, Scripts, Standalone Routes)
and lightweight (<5ms) filesystem stack detection (`detect_repo_stacks`).
"""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any, Iterable

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from skill_tree import (  # noqa: F401, E402
    BRANCH_LABELS,
    CLI_ROLE_ALIAS_MAP,
    ENTRY_ALIAS_ROLES,
    ROLE_INPUT_ALIASES,
    RUNTIME_CANONICAL_ROLES,
    SKILL_TREE_METADATA,
    VALID_ATTACH_TO,
    VALID_ATTACH_TO_SET,
    VALID_ROLES,
    VALID_TRIGGER_MODES,
    build_skill_tree,
    get_skill_meta,
    load_runtime_canonical_roles,
    normalize_role,
    resolve_cli_role_alias,
    resolve_role_skill_layers,
)

# Canonical skills that are intentionally standalone / direct-invoked or cross-cutting utilities
# rather than triggered by every build-task reuse manifest, explicitly registered so the
# `unwired-canonical-skill` contract lock guarantees zero silent orphan skills.
STANDALONE_SKILL_ROUTES: dict[str, str] = {
    "agent-bootstrap": "Cross-agent ~/.agents mounting, gateway setup, and symlink healing (invoked directly on environment bootstrap).",
    "cindy-runtime": "Cindy-native runtime primitive routing for async subagents, persistent teams, and scheduling.",
    "deep-research": "Multi-source deep research with citations and adversarial verification (invoked directly on research tasks).",
    "asset-screener": "Objective investment asset/ETF/gold/bond screening via Morningstar, WGC, and Graham ERP.",
    "portfolio-advisor": "Personal portfolio ledger diagnostics, FIFO redemption windows, and barbell DCA rebalancing.",
}

# Generic Apple/Swift technical cues only — NEVER hardcode product or project names here.
# Product repositories are detected dynamically from filesystem markers via `detect_repo_stacks(repo_dir)`.
_SWIFT_TECH_CUES = (
    r"\.swift\b|\bswift(?:ui|pm|data|testing)?\b|\bxcode(?:build|proj)?\b|\bxcworkspace\b"
    r"|\bios\b|\bmacos\b|\bwatchos\b|\btvos\b|\bvisionos\b|\bapple\b"
    r"|\bpreview(?:host(?:kit)?)?\b|\bshared-swift-kits\b"
)

_SWIFT_TOP_MARKERS = frozenset({"Package.swift", "project.yml", "project.yaml"})
_PYTHON_TOP_MARKERS = frozenset({"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"})
_NODE_TOP_MARKERS = frozenset({"package.json", "tsconfig.json"})
_SWIFT_SOURCE_SUBDIRS = ("Sources", "Apps", "Packages", "Tests", "Shared", "App", "src")


def detect_repo_stacks(repo_dir: str | Path | None) -> list[str]:
    """Deterministically detect repository tech stacks in <5ms from shallow filesystem markers.

    Detects:
      - `swift` (+ `apple`): `Package.swift`, `project.yml`, `*.xcodeproj`, `*.xcworkspace`,
        top-level `*.swift`, or bounded shallow scan under `Sources/`/`Apps/`/`Packages/`/`Tests/`/`Shared/`/`App/`.
      - `python`: `pyproject.toml`, `setup.py`, `setup.cfg`, `requirements.txt`.
      - `node`: `package.json`, `tsconfig.json`.
    """
    if not repo_dir:
        return []
    try:
        root = Path(repo_dir).expanduser()
        if not root.exists():
            return []
        if root.is_file():
            root = root.parent
        if not root.is_dir():
            return []
    except OSError:
        return []

    stacks: list[str] = []

    def _add(tag: str) -> None:
        if tag not in stacks:
            stacks.append(tag)

    is_swift = False
    is_python = False
    is_node = False
    candidate_subdirs: list[Path] = []

    try:
        for entry in root.iterdir():
            name = entry.name
            if name.startswith("."):
                continue
            if name in _SWIFT_TOP_MARKERS or name.endswith((".xcodeproj", ".xcworkspace", ".swift")):
                is_swift = True
            if name in _PYTHON_TOP_MARKERS:
                is_python = True
            if name in _NODE_TOP_MARKERS:
                is_node = True
            if not is_swift and name in _SWIFT_SOURCE_SUBDIRS and entry.is_dir():
                candidate_subdirs.append(entry)
    except OSError:
        return []

    if not is_swift and candidate_subdirs:
        # Bounded depth-3 walk (capped at 128 dir entries) to keep detection <5ms even on large repos.
        budget = 128
        queue: list[tuple[Path, int]] = [(sub, 1) for sub in candidate_subdirs]
        while queue and not is_swift and budget > 0:
            cur, depth = queue.pop(0)
            try:
                for child in cur.iterdir():
                    budget -= 1
                    if budget <= 0:
                        break
                    cname = child.name
                    if cname.startswith(".") or cname in {".build", "DerivedData", "node_modules", "__pycache__"}:
                        continue
                    if cname.endswith((".swift", ".xcodeproj", ".xcworkspace")) or cname in _SWIFT_TOP_MARKERS:
                        is_swift = True
                        break
                    if depth < 3 and child.is_dir():
                        queue.append((child, depth + 1))
            except OSError:
                continue

    if is_swift:
        _add("swift")
        _add("apple")
    if is_python:
        _add("python")
    if is_node:
        _add("node")
    return stacks


def normalize_detected_stacks(
    *,
    repo_dir: str | Path | None = None,
    repo_dirs: Iterable[str | Path] | None = None,
    detected_stacks: Iterable[str] | None = None,
) -> list[str]:
    """Combine explicit stack tags with filesystem-detected stacks from one or more repo directories."""
    merged: list[str] = []

    def _add_all(items: Iterable[str]) -> None:
        for raw in items:
            tag = str(raw or "").strip().lower()
            if tag and tag not in merged:
                merged.append(tag)

    if detected_stacks:
        _add_all(detected_stacks)
    if repo_dir:
        _add_all(detect_repo_stacks(repo_dir))
    if repo_dirs:
        for rd in repo_dirs:
            _add_all(detect_repo_stacks(rd))
    if "swift" in merged and "apple" not in merged:
        merged.append("apple")
    return merged


REUSE_SKILL_RULES: tuple[dict[str, Any], ...] = (
    {
        "skill": "my-designer",
        "role": "SwiftUI View / 120Hz PreviewHostKit / 视觉回溯与 OS 原生动态外观契约",
        "pattern": r"(?i)(?:\bswiftui\b|\b120hz\b|\bpreview(?:host(?:kit)?)?\b|\bliquid\s*glass\b|\bvisual\s*traceback\b|预览|运动页|页面|界面|设置页|设计|布局|留白|外观|色板|\bui\b|\bux\b)",
    },
    {
        "skill": "design-studio",
        "role": "灵感库入库、60-30-10 实测色板 (--measure-palette) 与 Web/Gallery 选型",
        "pattern": r"(?i)(?:\b60-30-10\b|\bmeasure-palette\b|\bgallery\b|\bvault\b|色板|灵感|画廊|动效)",
    },
    {
        "skill": "xcode-cli",
        "role": "SwiftPM / xcodebuild 构建测试路由与 Apple 预推门禁",
        "stacks": ("swift",),
        "pattern": rf"(?i)(?:{_SWIFT_TECH_CUES}|重构|运动页|运动页面|编译|构建)",
    },
    {
        "skill": "ios-concurrency-swiftui",
        "role": "Swift 6 Sendable/Actor 隔离、Task 取消生命周期、Observation 状态身份与 120Hz 弹簧/触觉反馈",
        "stacks": ("swift",),
        "pattern": rf"(?i)(?:{_SWIFT_TECH_CUES}|\b120hz\b|\bsendable\b|\bmainactor\b|\bobservation\b|\basyncstream\b|\btaskgroup\b|动画|手势|并发|状态)",
    },
    {
        "skill": "ios-architecture-testing",
        "role": "iOS/macOS 状态驱动导航、SwiftData 迁移、能力协议边界与 Swift Testing 参数化回归门禁",
        "stacks": ("swift",),
        "pattern": rf"(?i)(?:{_SWIFT_TECH_CUES}|\bswift\s*testing\b|\bcloudkit\b|\bhealthkit\b|\bnavigationstack\b|\bnavigationsplitview\b|导航|状态机|迁移|架构)",
    },
    {
        "skill": "ios-debugging-performance",
        "role": "iOS/macOS 缺陷隔离、Instruments 掉帧/内存剖析、SwiftPM MenuBar 签名公证与 App Store 隐私提审门禁",
        "pattern": r"(?i)(?:\binstruments\b|\bxctrace\b|\bmenubar\b|\bprivacyinfo\b|\bxcprivacy\b|\bnotariz(?:e|ation)\b|\bcodesign\b|掉帧|卡顿|性能|内存|崩溃|bug|排查|调试|公证|签名|打包|提审|上架|隐私清单)",
    },
    {
        "skill": "apple-qa-explorer",
        "role": "AXUIElement / ScreenCaptureKit / simctl 无侵入运行态探查 (QA-001..008)",
        "pattern": r"(?i)(?:\bqa-00[1-8]\b|\baxuielement\b|\bsimctl\b|遮挡|热区|真机|模拟器|\bqa\b)",
    },
    {
        "skill": "aidash-metrics",
        "role": "AIDash 指标与 aidata (L1_raw -> L5_apps) 血缘门禁",
        "pattern": r"(?i)(?:\baidash\b|\baidata\b|\bmetrics?\b|\broi\b|指标|看板|数仓)",
    },
    {
        "skill": "codebase-design",
        "role": "ODS/DWD/DWS/ADS 分层数仓建模与增量幂等契约",
        "pattern": r"(?i)(?:\baidata\b|\bdwd\b|\bdws\b|\bods\b|数仓|血缘|分层)",
    },
    {
        "skill": "skill-contract",
        "role": "渐进式披露技能包四道防爆阀门审计 (audit/eval/hygiene-facts)",
        "pattern": r"(?i)(?:\bskill(?:-contract|-retro)?\b|\beval-cases\b|\bvalve\b|技能|门禁|阀门)",
    },
    {
        "skill": "skill-retro",
        "role": "技能渐进式自演进、Handoff 四象限蒸馏与 T0 验效消融",
        "pattern": r"(?i)(?:\bskill-retro\b|\bhandoff-distill\b|\beffectiveness-audit\b|复盘|自进化|消融|水位线)",
    },
    {
        "skill": "repo-kit",
        "role": "shared-ci 仓库级合同 (RG-001..006) 与 verify 门禁治理",
        "pattern": r"(?i)(?:\brepo-kit\b|\brg-00[1-6]\b|\brepo-contract\b|仓库合同)",
    },
    {
        "skill": "code-review",
        "role": "跨厂商独立双轴审查 (Spec + Quality)",
        "pattern": r"(?i)(?:\bcode-review\b|\breview\b|审查|评审)",
    },
    {
        "skill": "team-lead",
        "role": "Goal/Task 独立 Worktree 波次编排、jev_client 网关调用与 R10 证据回执",
        "pattern": r"(?i)(?:\bjev\b|\bfalcon\b|\bsystem\s*one\b|\bworktree\b|\br10\b|\bgoal\b|重构|实现|打分|编排|任务)",
    },
    {
        "skill": "agent-bootstrap",
        "role": "跨 Agent ~/.agents 挂载、网关配置与 symlink 自愈",
        "pattern": r"(?i)(?:\bagent-bootstrap\b|~/\.agents|symlink|自挂载|环境挂载)",
    },
    {
        "skill": "asset-screener",
        "role": "客观基金/ETF/黄金/债券筛选对比、估值分位与晨星评级",
        "pattern": r"(?i)(?:\basset-screener\b|\bmorningstar\b|\betf\b|基金筛选|黄金|债券|估值分位)",
    },
    {
        "skill": "cindy-runtime",
        "role": "Cindy 原生运行时子智能体、持久团队与定时编排能力路由",
        "pattern": r"(?i)(?:\bcindy-runtime\b|\bcindy_subagent\b|\bcindy_orca\b)",
    },
    {
        "skill": "deep-research",
        "role": "多源深度调研、交叉核查与引用验证",
        "pattern": r"(?i)(?:\bdeep-research\b|深度调研|多源调研|交叉核查)",
    },
    {
        "skill": "portfolio-advisor",
        "role": "个人持仓账本诊断、FIFO 免赎回费窗口与全天候哑铃调仓",
        "pattern": r"(?i)(?:\bportfolio-advisor\b|\bfifo\b|持仓体检|资产配置|调仓|定投)",
    },
)

REUSE_SHARED_KIT_RULES: tuple[dict[str, Any], ...] = (
    {
        "kit": "shared-swift-kits",
        "component": "PreviewHostKit & Shared Swift Infra",
        "reason": "复用 120Hz 原生 PreviewHostKit 预览容器与跨 App 通用 Swift 基础设施，严禁重造预览宿主或私有容器",
        "stacks": ("swift",),
        "pattern": rf"(?i)(?:{_SWIFT_TECH_CUES}|\b120hz\b|预览|运动页|运动页面)",
    },
    {
        "kit": "shared-design-system",
        "component": "Strata Tokens & Semantic Dynamic Appearance",
        "reason": "复用 Strata 60-30-10 语义动态色板与通用视觉组件，100% 绑定 OS 原生动态系统外观，严禁硬编码色值或自建 .designTheme",
        "pattern": r"(?i)(?:\bswiftui\b|\b120hz\b|\bpreview\b|\bui\b|\bdesign\b|运动页|运动页面|页面|界面|设置页|色板|主题|外观|预览|样式)",
    },
    {
        "kit": "shared-telemetry",
        "component": "Unified Telemetry Schema & Event Bridge",
        "reason": "复用统一遥测 Schema 与埋点采集桥接层，避免单仓散落私有埋点格式",
        "pattern": r"(?i)(?:\btelemetry\b|\baidata\b|\baidash\b|\bmetrics?\b|\bjev\b|\bfalcon\b|埋点|遥测|指标|轨迹|打分)",
    },
    {
        "kit": "shared-ci",
        "component": "RG-001..006 Repo Gates & design_contract.py",
        "reason": "复用仓库级 RG-001..006 确定性门禁与 design_contract.py 静态校验，禁止复制 lint 脚本",
        "pattern": r"(?i)(?:\bci\b|\bverify\b|\brg-00[1-6]\b|\bgate\b|\blint\b|\bswift(?:ui)?\b|重构|门禁|校验)",
    },
)

REUSE_SCRIPT_RULES: tuple[dict[str, Any], ...] = (
    {
        "script": "skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py",
        "symbol": "audit-source --path <swift>",
        "reason": "0-Token 静态扫描 Swift 6 Sendable/MainActor/Task/ForEach/body/动效反模式 (CS-001..CS-016)",
        "stacks": ("swift",),
        "pattern": rf"(?i)(?:{_SWIFT_TECH_CUES}|\b120hz\b|\bsendable\b|\bmainactor\b|\bobservation\b|动画|手势|并发)",
    },
    {
        "script": "skills/ios-architecture-testing/scripts/audit_arch_testing.py",
        "symbol": "audit-source --path <swift>",
        "reason": "0-Token 静态扫描导航分叉、SwiftData 关系/恢复、能力协议边界与 Swift Testing 契约 (AT-001..AT-015)",
        "stacks": ("swift",),
        "pattern": rf"(?i)(?:{_SWIFT_TECH_CUES}|\bswift\s*testing\b|\bcloudkit\b|\bhealthkit\b|导航|状态机|迁移|架构)",
    },
    {
        "script": "skills/ios-debugging-performance/scripts/audit_debug_perf_release.py",
        "symbol": "audit-source --path <swift> / verify-bundle-spec",
        "reason": "0-Token 静态扫描静默吞错、主线程解码、MenuBar NSPanel、冷启权限与 App Store 隐私提审门禁 (DP-001..DP-013)",
        "pattern": r"(?i)(?:\binstruments\b|\bxctrace\b|\bmenubar\b|\bprivacyinfo\b|\bxcprivacy\b|\bnotariz(?:e|ation)\b|\bcodesign\b|掉帧|卡顿|性能|内存|崩溃|bug|排查|调试|公证|签名|打包|提审|上架|隐私清单)",
    },
    {
        "script": "skills/team-lead/scripts/jev_client.py",
        "symbol": "jev_decide / normalize_score",
        "reason": "统一经 Falcon (:19823/v1/systemone) 调用 Jev 快思考判断与 score 四级量表归一化，严禁裸调 :7024 或重写 HTTP 鉴权",
        "pattern": r"(?i)(?:\bjev\b|\bfalcon\b|\bsystem\s*one\b|\bnoul\b|\bscore\b|打分|快思考|判别|预判)",
    },
    {
        "script": "skills/my-designer/scripts/verify_design_cases.py",
        "symbol": "route / jev-gate",
        "reason": "复用设计路由、120Hz 预览证据链与视觉门禁校验",
        "pattern": r"(?i)(?:\bswiftui\b|\b120hz\b|\bpreview\b|\bui\b|运动页|运动页面|预览|界面|设置页|设计)",
    },
    {
        "script": "skills/skill-contract/scripts/skill_contract.py",
        "symbol": "audit / eval / hygiene-facts",
        "reason": "复用四道防爆阀门与零 Token 回归评测执行器",
        "pattern": r"(?i)(?:\bskill\b|\bcontract\b|\baudit\b|\beval\b|技能|阀门|门禁)",
    },
    {
        "script": "skills/team-lead/scripts/feedback_guard.py",
        "symbol": "pre-review-check",
        "reason": "复用 Owned Paths 隔离、Swift 最佳实践静态门禁、隐私路径脱敏与 R10 回执确定性门禁",
        "stacks": ("swift",),
        "pattern": r"(?i)(?:\bworktree\b|\br10\b|\bbrief\b|\breview\b|重构|运动页|运动页面|实现|任务)",
    },
    {
        "script": "skills/howto/scripts/howto_flow.py",
        "symbol": "--lookup / --reuse-manifest / --sink-triage",
        "reason": "复用 How-To 图谱检索、事前必复用清单生成与异常四级下沉预判",
        "pattern": r".+",
    },
)
