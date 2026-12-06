from __future__ import annotations

from .buddies_secretary_text_base import *

def _humanize_summary(text: str, goal_objective: str = "", limit: int = 80) -> str:
    raw = _summary(text, 1000)
    is_slug = bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,}", raw))
    if goal_objective and re.search(r"[一-龥]", goal_objective):
        cleaned_obj = _humanize_summary(goal_objective, "", limit)
        if re.search(r"[一-龥]{4,}", cleaned_obj):
            return _truncate_boundary(cleaned_obj, limit)
    if goal_objective:
        cleaned_obj = _humanize_summary(goal_objective, "", limit)
        if cleaned_obj and cleaned_obj != "完成交付" and (is_slug or "🌟" in cleaned_obj or re.search(r"[一-龥]{4,}", cleaned_obj)):
            return _truncate_boundary(cleaned_obj, limit)
    if is_slug and not re.search(r"[一-龥]", raw):
        return "完成交付"
    cleaned = re.sub(r"(?i)^(?:feat|fix|refactor|perf|chore|docs|test|ci|build)\s*(?:\([^)]+\))?!?:\s*", "", raw)
    cleaned = re.sub(r"(?i)^(?:\[goal\]\s*[A-Za-z0-9_-]+[:：]?\s*|writer\s+r\d+\s+commit\s+[0-9a-f]+\s*|committed\s+[0-9a-f]+\s*(?:with\s*)?|recorded\s+fixed_and_merged[^;]*;?\s*|folded\s+into\s+pr\b[^;]*;?\s*|merged\s+pr\b[^;]*;?\s*|pr\s+merged\b[^;]*;?\s*|status=[A-Za-z0-9_]+;?\s*|sha=[0-9a-f]+;?\s*|commit=[0-9a-f]+;?\s*|head_sha=[0-9a-f]+;?\s*|merge_sha=[0-9a-f]+;?\s*|goal [A-Za-z0-9_-]+ complete(?:d)?[;:]?\s*|all tasks done[^;]*;?\s*|all acceptance criteria verified[^;]*;?\s*|pr (?:squash-)?merged to main[^;]*;?\s*|tl 已在 herdr[^;]*;?\s*|quiet-monitor:[^;]*;?\s*|r10 at receipts/[^;]*;?\s*|skill-retro-[\w-]+[；;]?\s*|3 regex boundary findings[^;]*;?\s*|apple-qa-explorer skill built[^;]*;?\s*)+", "", cleaned)
    cleaned = re.sub(r"(?i)^merge\s+pull\s+request\b.*$", "", cleaned)
    cleaned = re.sub(r"^在\s+~/Development/[A-Za-z0-9_./-]+\s*", "", cleaned)
    cleaned = re.sub(r"^\s*你是(?:重建后的)?\s*([A-Za-z0-9_.-]+)?\s*专属\s*M2.*$", lambda m: f"完成 {m.group(1) or '专属'} 协同会话挂载与账本对齐", cleaned)
    cleaned = re.sub(r"\s*\([0-9a-f]{7,40}\)\s*$", "", cleaned)
    cleaned = re.sub(r"\s*\(#\d+\)\s*$", "", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned).strip(" -·:：,，;")
    if not cleaned:
        return _truncate_boundary(goal_objective or "完成交付", limit)
    if not re.search(r"[一-龥]{3,}", cleaned):
        lowered = cleaned.casefold()
        phrase_rules = (
            (r"^absorb 18 apple/swift/ux/qa vault contracts.*$", "🌟 亮点：吸收 18 项 Apple/Swift/UX/QA 知识库契约并跨独立 Agent 落盘"),
            (r"^cindy buddy return bridge, delivery state machine.*$", "🌟 亮点：打通 Cindy Buddy 双向回传桥接、投递状态机与看门狗自愈"),
            (r"^add falcon sqlite jev probe and grey-zone calibration.*$", "新增 Falcon SQLite Jev 探针与灰区校准回路"),
            (r"^harden m2 context eviction, falcon source keys.*$", "加固 M2 上下文驱逐保护、Falcon 密钥与跨设备槽位隔离"),
            (r"^saber design system evolution\s*(?:&|and)\s*gemini 4\s*/\s*astra routing.*$", "🌟 亮点：完成 Saber 设计系统演进与 Gemini 4 / Astra 路由升级"),
            (r"^m2 doc-only m1-only boundary\s*(?:&|and)\s*cli-agnostic background m1 dispatch.*$", "收敛 M2 纯文档边界与 CLI 无关后台 M1 派发"),
            (r"^consolidate skills, add agent-bootstrap\s*(?:&|and)\s*wire vault paths.*$", "整合技能体系、新增 agent-bootstrap 并打通知识库路径"),
            (r"^source daily brief in progress exclusively from tia-463 m3 board.*$", "日报在途跟进直连 TIA-463 M3 实时看板"),
            (r"^single-row 4-orb picker dock\s*(?:&|and)\s*testflight watch hr integration.*$", "🌟 亮点：落地单行 4-Orb 动作底栏并打通 TestFlight 手表心率"),
            (r"^exercisepickerview scroll hijack fix\s*(?:&|and)\s*dynamic system safe-area keyboard.*$", "修复动作选择页滚动劫持与动态键盘安全区"),
            (r"^(?:execute 3-layer progressive funnel on cyclingapp.*|saber 60-30-10 today readiness redesign.*)$", "🌟 亮点：落地骑行页三层渐进式漏斗重设计"),
            (r"^update skills/my-designer/skill\.md,?\s*preserve the native pre.*$", "更新 my-designer 技能契约并守住原生预览边界"),
            (r"^revert\s+(?:pr\s*)?.*layout regressions.*warm.*palette.*$", "恢复宽松卡片骨架并收紧骑行页暖色盘对比度"),
            (r"^axis 1 today structure\s*\+\s*warm 60-30-10.*$", "推进骑行页暖色盘 60-30-10 结构审查与调优"),
            (r"^add subcommand_only status rollup with default linear sync.*$", "新增 subcommand_only 状态汇总与默认 Linear 同步"),
            (r"^add four-tier score criteria and normalize jev scores.*$", "补齐四档评分量表并归一化 Jev 分数至 [0,1]"),
            (r"^add clickable links and prevent 404 learning pages$", "新增可点击链接并修复学习页面 404"), (r"^add non-intrusive macos/ios qa explorer skill(?: and| &) my-designer bridge$", "新增非侵入式 macOS/iOS QA 探索技能与 my-designer 桥接"),
            (r"^add qa runtime introspection hook & menubar ax ids$", "新增 QA runtime introspection hook 与 MenuBar AX ID"), (r"^close (\d+) live qa bugs across (.+)$", r"修复 \1 项线上 QA 缺陷（\2）"),
            (r"^stage 3 6d retro\s*[—–-]\s*(.+)$", lambda m: "完成三阶段 6D 自演进复盘与去重加固" if "dedup" in m.group(1).casefold() else f"完成三阶段 6D 自演进复盘（{m.group(1)}）"), (r"^publish (\d{4}-\d{2}-\d{2}) learning articles?\s*(?:\([^)]*\))?\s*knowledge-vault$", r"发布 \1 学习文章并沉淀卡片"),
            (r"^completed 6d m1 skill-retro\s+(?:for|on)\s+([A-Za-z0-9_.-]+).*$", r"完成 \1 6D 技能自演进深度复盘"), (r"^completed 6d m1 skill-retro$", "完成 6D 技能自演进深度复盘"), (r"^eliminate goal workbench scroll hitches\s*(?:&|and)\s*tighten focus bucket$", "消除 Goal workbench 滚动卡顿并收紧焦点分桶"),
            (r"^enforce <=16kb cli/brief output caps & cli compatibility locks$", "收敛 CLI 与简报输出上限（<=16KB）并加固 CLI 兼容锁"), (r"^integrate cindy's buddies daily secretary summary at 06:00 cst$", "集成 06:00 CST Cindy's Buddies 每日秘书汇总"),
            (r"^6d progressive evolution(?:\s+(?:for|on|in)\s+([A-Za-z0-9_.-]+))?.*$", lambda m: f"升级 {m.group(1)} 6 维渐进式自演进与抽屉路由门禁" if m.group(1) else "升级 6 维渐进式自演进与抽屉路由缓存门禁"), (r"^evolve team-lead(?:\s+([A-Za-z0-9_.-]+))?.*$", lambda m: f"演进 team-lead {m.group(1)} 波次调度与门禁协同" if m.group(1) and m.group(1).casefold() not in {"skill", "workflow", "and", "with"} else "演进 team-lead 波次调度与门禁协同"),
            (r"^scope (?:repo-kit )?rg-001.*exemptions$", "收敛 RG-001 个人命名空间 Fork 豁免边界"), (r"^calibrate hzn3 targeted-verify & first-fault attribution lock$", "校准 HZN3 靶向验证与首错归因物理锁"),
            (r"^(?:fix\s+|calibrate\s+)?hzn3\s+targeted[- ]verify.*", "校准 HZN3 靶向验证与首错归因锁"), (r"^cap route/inspect-json output <=16kb.*", "限制 route/inspect-json 输出体积（<=16KB）并升级对抗评测"),
            (r"^cap my-designer visible.*", "收敛 my-designer 可见抽屉与输出体积"), (r"^skill-retro:\s*harden\s+([A-Za-z0-9_.-]+).*$", lambda m: f"加固 {m.group(1)} 自演进输出上限与兼容锁" if m.group(1).casefold() not in {"output", "cli", "the", "cap", "caps"} else "加固 skill-retro 自演进输出上限与兼容锁"),
            (r"^created private leepepe/cyclingapp remote.*", "创建私有远端仓库并推送主分支与 TestFlight 配置"), (r"^primary cyclingapp.*", "完成骑行主页核心交互与组件构建"),
            (r"^explicit 4[x×]6.*", "规范组件 4×6 网格布局与间距约束"), (r"^persistent trailing.*", "补齐持久右侧操作栏与交互反馈"),
            (r"^removed aiiconorbview.*", "移除冗余悬浮球组件并收敛导航视觉"), (r"^implemented five tra.*", "实现 5 套训练卡片布局与状态切换"),
            (r"^full-bleed today her.*", "完成今日骑行全出血头图与路线预览"), (r"^score pill contrast.*", "修复评分胶囊对比度并支持全屏路线地图"),
            (r"^full-screen route-ma.*", "修复全屏路线地图顶部安全区遮挡与底栏收起"), (r"^live work-status\.json refreshed.*", "刷新 work-status 实时数仓快照并重装本地 AIDash 应用"),
            (r"^stage 3 deep attribution.*?(my-designer|[a-z0-9]+-[a-z0-9-]+).*$", r"完成 \1 三阶段深度归因与物理锁加固"), (r"^diagnose[\s\S]*hzn3.*", "诊断并修复 agent-retro HZN3 过早全量验证与返工绕路"),
            (r"^restore exact _legacy_vault_negation_re.*", "恢复 howto 对 save-tool/vault 旧版否定边界红线校验"), (r"^scope strict-negation preservation.*", "收敛 howto 复合否定与主题规则边界校验"),
            (r"^adversative.*designtheme.*", "修复 howto 英文转折词与主题规则边界误判"), (r"^/?applications?/([A-Za-z0-9_.-]+)\.app rebuilt & reinstalled.*$", r"完成 \1.app 本地重编译安装与验收"),
            (r"^cap ([A-Za-z0-9_./-]+)\s+output <=16kb.*$", r"限制 \1 输出体积（<=16KB）并加固兼容锁"), (r"^cap .*output <=16kb.*$", "限制审计输出体积（<=16KB）并加固兼容锁"), (r"^([A-Za-z0-9_.-]+)\s+rebuilt & reinstalled.*$", r"完成 \1 本地重编译安装与验收"), (r"^rebuilt & reinstalled$", "完成本地应用重编译安装与验收"),
            (r"^post_fix_count=\d+.*$", "复盘验证零回退并通过门禁"), (r"^resolve secretary r.*", "修复每日秘书引用与链接渲染"),
            (r"^(?:新增\s+|add\s+)?buddies daily se.*", "新增每日秘书汇总模块"), (r"^gate qa introspecti.*", "为 QA 自省监听器增加显式开关与鉴权"),
            (r"^normalize cli tile.*", "规范化 CLI 磁贴状态展示"), (r"^expose introspectio.*", "暴露 QA 自省状态接口与标识"),
            (r"^satisfy qa introspe.*", "对齐 QA 自省门禁与契约校验"), (r"^preserve full clause subject.*", "保留完整子句主语以修复边界误判"),
            (r"^retire\s+11\s+legacy\s+speckit.*", "退役 11 个旧版 speckit-* 包装脚本并收敛技能入口"),
            (r"^wire\s+daily\s+0-token\s+capability-radar.*", "打通每日 0-Token 底盘能力雷达刷新与 Stage 3 巡检"),
            (r"^bound\s+github_ci\s+job\s+sampling.*", "收敛 github_ci 采样预算并加固 iCloud 镜像防阻塞保护"),
            (r"^(?:fix\s+gtt\s+blocker\s+duplicate.*|修复\s+gtt\s+blocker.*)$", "修复 GTT Blocker 重复建单漏洞并打通无人值守回流同步"),
            (r"^sync\s+(\d+)\s+active\s+skills.*capability-radar.*$", r"同步 \1 个活跃技能、接入 capability-radar/v1 并接入双工作台"),
            (r"^reuse\s+cached\s+completed\s+github_ci\s+jobs.*$", "复用已完结 github_ci 缓存并收敛数仓采集预算"),
            (r"^codify\s+host-agnostic\s+explicit-m3/default-m2.*$", "固化宿主无关 Explicit-M3/Default-M2 契约并修复回执死锁等待"),
            (r"^scope\s+auto-attachment.*buddy\s+m2\s+sessions.*$", "收敛 m2-dispatcher 自动挂载范围至 Buddy M2 与个人项目"),
            (r"^(?:refactor\s+secretary\s+4-block\s+console.*|重构\s+cindy\s+buddy.*每日秘书.*)$", "重构每日秘书总控视图并将每日学习路由至灵感猎手"),
            (r"^consolidate\s+zombie\s+skills\s*\(([^)]+)\).*$", r"整合冗余技能（\1）、校准双语触发器并接入周度清理"),
            (r"^implement\s+zero-manual\s+unattended\s+loopback.*$", "落地零手动无人值守闭环引擎（TK-07 / TK-12 / TK-13）"),
            (r"^split\s+host\s+profiles\s+and\s+calibrate\s+bare-chat\s+recall.*$", "实现能力雷达双机分家并校准裸聊召回率"),
            (r"^wave\s+28\s+5-step\s+proactive\s+positive\s+discussion.*$", "落地 Wave 28 五步正向讨论主动沉淀闭环"),
            (r"^(?:add|新增)\s+capability_radar\.py.*capability-radar/v1\s+contract.*$", "新增 capability_radar.py 与 capability-radar/v1 契约"),
            (r"^(?:d\s+)?cleanly\s+inside\s+packages/([A-Za-z0-9_.-]+).*$", r"完成 \1 原生插件实现、单测与打包验收"),
            (r"^historical\s+drained\s+goal\s+reconciled.*$", "历史已完结 Goal 账本对账收口"),
        )
        mapped = next((re.sub(pattern, replacement, cleaned, flags=re.I) for pattern, replacement in phrase_rules if re.match(pattern, lowered)), "")
        if mapped:
            return _truncate_boundary(mapped, limit)
    had_machine_prefix = cleaned != raw
    if had_machine_prefix and re.search(r"[A-Za-z]{3,}", cleaned) and not re.search(r"[一-龥]", cleaned):
        replacements = ((r"(?<![/.-])\badd\b(?![/.-])", "新增"), (r"(?<![/.-])\bfix(?:es|ed)?\b(?![/.-])", "修复"), (r"(?<![/.-])\bclose(?:s|d)?\b(?![/.-])", "修复"), (r"(?<![/.-])\bremove\b(?![/.-])", "移除"), (r"(?<![/.-])\beliminate\b(?![/.-])", "消除"), (r"(?<![/.-])\bintegrat(?:e|es|ed)\b(?![/.-])", "集成"), (r"(?<![/.-])\benforce\b(?![/.-])", "强化"), (r"(?<![/.-])\bpreserve\b(?![/.-])", "保留"), (r"(?<![/.-])\bimprove\b(?![/.-])", "改进"), (r"(?<![/.-])\bprevent\b(?![/.-])", "防止"), (r"(?<![/.-])\bensure\b(?![/.-])", "确保"), (r"(?<![/.-])\bpublish(?:ed)?\b(?![/.-])", "发布"), (r"(?<![/.-])\bupdate\b(?![/.-])", "更新"), (r"(?<![/.-])\bcreate(?:d)?\b(?![/.-])", "创建"))
        for pattern, replacement in replacements: cleaned = re.sub(pattern, replacement, cleaned, flags=re.I)
        cleaned = re.sub(r"\b(?:the|a|an|to|for|with|and|from|on|in|of)\b", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    refined = _jev_refine(cleaned)
    return _truncate_boundary(refined or cleaned, limit)


__all__ = [name for name in globals() if not name.startswith("__")]
