"""Helper module for agent-retro rollup item synthesis, receipt correlation, and Linear/Multica publishing."""
from __future__ import annotations

from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable, Mapping

from . import base as _base
globals().update({k: v for k, v in vars(_base).items() if not k.startswith("__")})

_METRIC_LABELS: dict[str, tuple[str, str]] = {
    "R1_m3_prompt_prelock": ("顶层入口提前锁死提示词边界", "收敛个人入口提示词预锁死，交由下游调度探查拆解"),
    "R2_m2_direct_code_edit": ("调度层越界直改代码或跳过主控", "加固调度层纯文档与派发边界门禁"),
    "R3_m1_inline_overwork": ("主控层同步阻塞或超范围直改", "强制异步后台派发写者并限制主控直改文件数"),
    "R4_session_skill_pollution": ("单会话混装过多技能导致上下文污染", "按角色与任务边界收敛单会话技能挂载"),
    "R5_reviewer_same_vendor": ("审查者与写者同源路由未跨厂商隔离", "强制异构模型路由以保障独立双轴审查"),
    "H1_zombie_drifted_goals": ("僵尸台账未闭环或缺失活动会话", "巡检清理陈旧 in_progress 台账并补齐终态事件"),
    "H2_initial_sha_false_lock": ("初始 0-diff 基线误报输入阻塞", "校准首轮工作树基线校验逻辑"),
    "H3_r10_receipt_gap_or_dirty_schema": ("完结台账缺失验收回执或字段不齐", "收口前强制跑 pre-review-check 校验回执落盘"),
    "H4_compaction_and_handoff_loss": ("跨跳交接或上下文压缩丢失关键约束", "将核心约束固化入磁盘简报并校验全文件重读"),
    "H5_cross_skill_contract_drift": ("跨技能契约或数仓口径漂移", "同步上下游技能脚本契约与门禁断言"),
    "I1_cold_start_greedy_drawer_read": ("冷启动贪婪预读多个参考抽屉", "按路由表延迟按需读取参考抽屉"),
    "I2_mandatory_l2_cli_skip": ("跳过必跑检查脚本直奔手写", "在入口固化必跑脚本探针与门禁"),
    "I3_l2_exit2_and_output_bloat": ("脚本参数报错或输出超预算膨胀", "补齐 CLI 兼容参数别名、自解释报错与输出预算截断"),
    "I4_manual_poll_loop": ("高频手工轮询状态浪费回合", "改用 goal-supervisor watch 或异步完成通知"),
    "I5_cross_agent_wild_glue": ("跨会话重复手写胶水探针命令", "将高频手工探针沉淀为标准 CLI 子命令"),
    "E1_blind_spin_loop_vs_progressive_catch": ("相同失败命令盲目重试自旋", "报错时先读参考抽屉或 --help 自省再重试"),
    "E2_r3_plus_divergence": ("多轮审查打回未收敛", "前置对齐 spec.md 边界并在二轮打回时升档写者"),
    "E3_gate_escape_and_uncrystallized_spec_gap": ("本地验证漏放导致远端 CI 失败", "将远端门禁断言同步下沉至本地 verify"),
    "E4_unfaithful_receipt_and_cancelled_noise": ("回执验证证据失真或误判取消状态", "基于同轨迹真实 exit=0 事件校验回执与合并状态"),
    "F1_permission_stall_count": ("权限弹窗阻塞自动执行链路", "收敛安全白名单与自动放行策略"),
    "F2_owner_abort_rate": ("执行偏航触发人工中断", "在共创阶段提前对齐关键分叉点"),
    "F3_mid_flight_owner_correction": ("运行中频繁触发人工纠偏", "将高频人工纠偏规则沉淀入技能红线"),
    "HZN1_context_carry_tax": ("父子会话重复全量读取相同大文件", "通过文件指针简报传递行号区间避免重复全读"),
    "HZN2_wakeup_lag_and_missed_parallelism": ("波次唤醒延迟或错失无冲突并行", "用 goal-queue 自动推导并行波次并及时唤醒"),
    "HZN3_rework_detour_and_premature_full_verify": ("过早跑全量验证导致返工绕路", "执行靶向单测优先策略，收口前再跑全量验证"),
    "HZN4_context_fatigue_inflection": ("长周期会话后期推理质量衰减", "到阈值及时拆分波次或委托独立子任务"),
    "HZN5_steering_overkill_mechanical_span": ("高配主控模型空转处理纯机械巡检", "将机械巡检下沉至零成本脚本或轻量 Worker"),
}


def _receipt_skill_map(receipts: list[dict[str, Any]], *, day: str | None = None) -> dict[str, dict[str, Any]]:
    resolved: dict[str, dict[str, Any]] = {}
    for row in receipts:
        status = str(row.get("status") or "UNKNOWN")
        if status not in {"FIXED_AND_MERGED", "HEALTHY_NO_ISSUES", "CROSS_SKILL_RELAY"}:
            continue
        path_str = str(row.get("path") or "")
        text = str(row.get("text") or "")
        m_skill = re.search(r"-\s*Skill:\s*`?([a-z0-9][a-z0-9_-]*)`?", text, re.I) or re.search(r"(?:agent|skill)-retro-([a-z0-9][a-z0-9_-]*)/receipts/", path_str, re.I)
        if not m_skill:
            continue
        skill = m_skill.group(1).lower()
        if not is_valid_skill_slug(skill):
            continue
        m_sha = re.search(r"Merge SHA:\s*`?([0-9a-f]{7,40})`?", text, re.I)
        m_pr = re.search(r"-\s*PR:\s*([^\n]+)", text, re.I)
        resolved[skill] = {
            "skill": skill,
            "status": status,
            "merge_sha": m_sha.group(1) if m_sha else None,
            "pr": m_pr.group(1).strip() if m_pr else None,
            "path": path_str,
        }
    return resolved


def _extract_subpattern_detail(item: Mapping[str, Any]) -> str:
    evidence = [str(x) for x in (item.get("evidence") or []) if str(x).strip()]
    metric = str(item.get("metric") or "")
    label, _ = _METRIC_LABELS.get(metric, ("轨迹异常信号", "收敛技能门禁与自省规则"))
    if not evidence:
        return label
    first = evidence[0]
    if ":" in first:
        first = first.split(":", 1)[1].strip()
    first = re.sub(r"\[[A-Za-z0-9_-]+\]\s*", "", first)
    first = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "", first)
    first = re.sub(r"(?<![A-Za-z0-9_-])[0-9a-f]{7,40}(?![A-Za-z0-9_-])", "", first)
    first = re.sub(r"(?<![A-Za-z0-9_-])(?:S(?:1[0-2]|[1-9])|M[1-5]|EV-\d{1,4}|DC-\d{1,4}|H[1-5]|R10|V[1-5])(?![A-Za-z0-9_-])", "", first)
    script_m = re.search(r"([A-Za-z0-9_.-]+\.(?:py|sh|ts|md))\b", first)
    script_hint = f"`{script_m.group(1)}` " if script_m else ""
    if "exit=2" in first and "tool output >20KB" in " ".join(evidence):
        return f"{script_hint}CLI 参数报错与输出超预算膨胀"
    if "exit=2" in first:
        return f"{script_hint}CLI 参数校验报错（exit=2）"
    if "tool output >20KB" in first or ">20KB" in first:
        return f"{script_hint}单次工具输出超 20KB 预算"
    if "duplicate full reads" in first:
        return f"{script_hint}父子会话重复全量读取"
    if "manual polls" in first or "manual glue" in first:
        return f"{script_hint}高频手工轮询或胶水脚本"
    if "active ledger without matching live session" in first:
        return "陈旧 in_progress 台账未及时收口"
    if "completed ledger has no receipt" in first:
        return "完结台账缺失验收回执"
    if "synchronous subagent dispatch" in first:
        return "主控同步阻塞派发子任务"
    return f"{script_hint}{label}".strip()


def build_rollup_issue_items(
    scan: dict[str, Any],
    receipts: list[dict[str, Any]],
    *,
    selected_fn: Callable[..., list[dict[str, Any]]],
    pick_top: int = 3,
) -> list[dict[str, Any]]:
    receipt_map = _receipt_skill_map(receipts)
    pool = selected_fn(scan, max(pick_top + len(receipt_map) + 3, 8))
    items: list[dict[str, Any]] = []
    used_skills: set[str] = set()

    for cand in pool:
        if len(items) >= pick_top:
            break
        skill = str(cand.get("upstream_skill") or cand.get("skill") or "unknown")
        if not skill or skill in used_skills:
            continue
        metric = str(cand.get("metric") or "")
        count = int(cand.get("post_fix_count", cand.get("count", 0)) or cand.get("count", 0) or 1)
        sessions = int(cand.get("scenario_sessions") or len(cand.get("session_ids") or []) or 1)
        subpattern = _extract_subpattern_detail(cand)
        _, action_hint = _METRIC_LABELS.get(metric, ("轨迹异常信号", "收敛技能门禁与确定性检查"))
        rec = receipt_map.get(skill.lower())
        if rec and rec["status"] == "FIXED_AND_MERGED":
            pr_note = f"（{rec['pr']}）" if rec.get("pr") and not re.search(r"[0-9a-f]{7,40}", str(rec.get("pr"))) else ""
            items.append({
                "checked": True,
                "what": f"[已修复] `{skill}`：{subpattern}{pr_note}",
                "why": f"本周期已合入物理锁并消除 {count} 次同类信号（覆盖 {sessions} 个会话）",
            })
            used_skills.add(skill)
            continue
        if rec and rec["status"] == "HEALTHY_NO_ISSUES":
            continue
        items.append({
            "what": f"治理 `{skill}`：{subpattern}",
            "why": f"近 {sessions} 个会话出现 {count} 次信号，{action_hint}",
        })
        used_skills.add(skill)

    if len(items) < pick_top:
        for skill_lower, rec in sorted(receipt_map.items()):
            if len(items) >= pick_top:
                break
            if skill_lower in {s.lower() for s in used_skills}:
                continue
            if rec["status"] == "FIXED_AND_MERGED":
                items.append({
                    "checked": True,
                    "what": f"[已修复] `{skill_lower}`：本周期轨迹复盘物理锁已合入",
                    "why": "关联复盘回执已验证通过并归档",
                })
                used_skills.add(skill_lower)

    if not items:
        items = [{"what": "保留当前观测池并等待更多场景", "why": "当前没有达到派发阈值的可执行异常"}]
    return items


def _default_multica_runner(
    command: list[str], *, stdin_text: str | None = None,
    multica_bin: str | None = None, server_url: str | None = None,
    workspace_id: str | None = None,
) -> subprocess.CompletedProcess[str]:
    binary = multica_bin or os.environ.get("MULTICA_BIN") or shutil.which("multica") or "/opt/homebrew/bin/multica"
    cmd = [binary]
    if server_url:
        cmd += ["--server-url", server_url]
    if workspace_id:
        cmd += ["--workspace-id", workspace_id]
    cmd += command
    env = dict(os.environ)
    if server_url:
        env["MULTICA_SERVER_URL"] = server_url
    if workspace_id:
        env["MULTICA_WORKSPACE_ID"] = workspace_id
    return subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, env=env, check=False)


def _parse_multica_json(proc: subprocess.CompletedProcess[str], context: str) -> Any:
    if proc.returncode != 0:
        raise RuntimeError(f"multica {context} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout or '').strip()[:300]}")
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"multica {context} returned invalid JSON: {raw[:300]}") from exc


def _telemetry_issue_markdown(markdown: str, *, day: str, sessions: int, coverage: str) -> str:
    marker = f"agent-retro-autopilot-{day}"
    result = markdown.replace(f"<!-- multica-cursor:agent-retro-{day} -->", f"<!-- multica-cursor:{marker} -->")
    telemetry = f"- **Telemetry**: `sessions={sessions}` · `coverage={coverage}`"
    if "</details>" in result and telemetry not in result:
        result = result.replace("</details>", telemetry + "\n</details>", 1)
    return result


def _apply_agent_retro_issue(
    *, title: str, description: str, assignee_id: str, priority: str, status: str,
    server_url: str, workspace_id: str, runner: Callable[..., subprocess.CompletedProcess[str]],
) -> dict[str, Any]:
    listed_proc = runner(["issue", "list", "--assignee-id", assignee_id, "--limit", "50", "--output", "json"],
                         server_url=server_url, workspace_id=workspace_id)
    listed = _parse_multica_json(listed_proc, "issue list")
    issues = listed.get("issues", []) if isinstance(listed, Mapping) else (listed if isinstance(listed, list) else [])
    marker = re.search(r"agent-retro-autopilot-\d{4}-\d{2}-\d{2}", description)
    cursor = marker.group(0) if marker else ""
    existing = next((item for item in issues if isinstance(item, Mapping) and str(item.get("status") or "").lower() not in {"done", "cancelled", "canceled"}
                     and (str(item.get("title") or "") == title or (cursor and cursor in str(item.get("description") or "")))), None)
    if existing is not None and (existing.get("id") or existing.get("identifier")):
        target = str(existing.get("id") or existing.get("identifier"))
        proc = runner(["issue", "update", target, "--title", title, "--description-stdin", "--priority", priority,
                       "--status", status, "--assignee-id", assignee_id, "--no-start", "--output", "json"],
                      stdin_text=description, server_url=server_url, workspace_id=workspace_id)
        return {"action": "updated_existing", "issue": _parse_multica_json(proc, "issue update"), "dedup_key": cursor}
    proc = runner(["issue", "create", "--title", title, "--priority", priority, "--status", status,
                   "--assignee-id", assignee_id, "--description-stdin", "--output", "json"],
                  stdin_text=description, server_url=server_url, workspace_id=workspace_id)
    return {"action": "created", "issue": _parse_multica_json(proc, "issue create"), "dedup_key": cursor}


def _sync_linear_agent_retro(*, title: str, description: str, day: str, client: Any = None) -> dict[str, Any]:
    """Use the existing Linear client only when explicitly requested by --sync-linear."""
    body = str(description or "").strip()
    if not body:
        raise ValueError("Linear sync requires a non-empty Dual-Zone markdown description")
    marker = f"<!-- multica-cursor:agent-retro-autopilot-{day} -->"
    if marker not in body:
        body = f"{marker}\n\n{body}"
    linear_owner_id = ""
    if client is None:
        path = ROOT / "skills" / "linear-board" / "scripts" / "daily-brief.py"
        spec = importlib.util.spec_from_file_location("agent_retro_linear_bridge", path)
        if spec is None or spec.loader is None:
            raise RuntimeError("Linear client bridge unavailable")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        client = module._load_linear_client(dry_run=False)
        linear_owner_id = str(getattr(module, "OWNER_ID", "") or "")
    if client is None:
        raise RuntimeError("Linear credentials unavailable for --sync-linear")
    team = client.team_metadata("TIA")
    issues = client.list_issues("TIA", limit=None)
    existing = next((item for item in issues if marker in str(item.get("description") or "") or item.get("title") == title), None)
    kwargs: dict[str, Any] = {"title": title, "description": body, "assignee_id": linear_owner_id or DEFAULT_OWNER_ID}
    if existing:
        updated = client.update_issue(existing["id"], **kwargs)
        if isinstance(updated, dict):
            updated.setdefault("description", body)
        return updated
    states = team.get("states", {}).get("nodes", [])
    todo = next((state for state in states if str(state.get("name", "")).casefold() == "todo"), None)
    kwargs.update({"team_id": team["id"], "state_id": todo["id"] if todo else None, "parent_id": None})
    created = client.create_issue(**kwargs)
    if isinstance(created, dict):
        created.setdefault("description", body)
    return created
