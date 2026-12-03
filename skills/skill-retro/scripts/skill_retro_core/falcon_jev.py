"""Zero-token Falcon SQLite Jev health and anomaly extraction."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from .common import DEFAULT_SKILLS_ROOT, redact_payload, redact_text

FALCON_DEFAULT_DB = Path.home() / "Library" / "Application Support" / "Falcon" / "falcon.sqlite"
_AGENT_T0_FALLBACK_SKILL: dict[str, str] = {
    "explorer": "team-lead",
    "writer": "team-lead",
    "reviewer": "team-lead",
    "goal-task": "team-lead",
    "goal-target-task": "team-lead",
}


def _falcon_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        return json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _falcon_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _falcon_received_epoch(value: Any) -> float | None:
    num = _falcon_number(value)
    if num is not None:
        return num
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _falcon_is_post_t0(received_at: Any, t0_epoch: float | None) -> bool:
    epoch = _falcon_received_epoch(received_at)
    # Legacy rows without a usable clock remain actionable rather than hidden.
    return t0_epoch is None or epoch is None or epoch <= 0.0 or epoch > t0_epoch


def _resolve_agent_t0_epoch(agent: str, *, skills_root: Path | None = None) -> float | None:
    root = (skills_root or DEFAULT_SKILLS_ROOT).expanduser()
    norm = str(agent or "").strip().lower().replace("_", "-")
    target_skill = _AGENT_T0_FALLBACK_SKILL.get(norm, norm)
    skill_dir = root / target_skill
    if not skill_dir.is_dir():
        return None
    mtimes: list[float] = []
    try:
        for path in skill_dir.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts or path.name.startswith("."):
                continue
            try:
                mtimes.append(float(path.stat().st_mtime))
            except OSError:
                continue
    except OSError:
        return None
    return max(mtimes) if mtimes else None


def _falcon_agent(summary: Any, source_name: Any) -> str:
    payload = _falcon_json(summary)
    metadata = payload.get("metadata") if isinstance(payload, dict) else {}
    raw = metadata.get("X-Falcon-Agent") if isinstance(metadata, dict) else None
    raw = raw if str(raw or "").strip() else source_name
    return str(raw or "unknown").strip().lower().replace("_", "-").replace(" ", "-") or "unknown"


def _falcon_request_questions(value: Any) -> list[str]:
    payload = _falcon_json(value)
    questions = payload.get("questions") if isinstance(payload, dict) else {}
    if isinstance(questions, dict):
        return sorted(str(key) for key in questions)
    if isinstance(questions, list):
        return sorted(str(item.get("id") or item.get("question_id")) for item in questions if isinstance(item, dict) and (item.get("id") or item.get("question_id")))
    return []


def _falcon_table(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return row is not None


def _falcon_db_path(db_path: Path | str | None) -> Path:
    return Path(db_path).expanduser() if db_path else FALCON_DEFAULT_DB


def _falcon_open(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _falcon_health_report(*, db_path: Path, min_samples: int, grey_threshold: float, skill: str | None, skills_root: Path | None = None) -> dict[str, Any]:
    if not db_path.is_file():
        return {
            "ok": False,
            "schema": "falcon-jev-health/v1",
            "available": False,
            "status": "db_not_found",
            "db_path": redact_text(str(db_path)),
            "error": f"database not found: {redact_text(str(db_path))}",
            "agents": [],
            "anomalies": [],
            "anomaly_count": 0,
        }
    try:
        con = _falcon_open(db_path)
    except (OSError, sqlite3.Error) as exc:
        return {"ok": False, "schema": "falcon-jev-health/v1", "available": False, "status": "db_error", "db_path": redact_text(str(db_path)), "error": str(exc), "agents": [], "anomalies": [], "anomaly_count": 0}
    try:
        if not _falcon_table(con, "requests") or not _falcon_table(con, "questions"):
            return {"ok": False, "schema": "falcon-jev-health/v1", "available": False, "status": "schema_missing", "db_path": redact_text(str(db_path)), "error": "requests/questions tables are required", "agents": [], "anomalies": [], "anomaly_count": 0}
        req_cols = {str(r[1]) for r in con.execute("PRAGMA table_info(requests)").fetchall()}
        received_col = "r.received_at" if "received_at" in req_cols else "NULL AS received_at"
        source_expr = "s.name AS source_name" if _falcon_table(con, "sources") else "'' AS source_name"
        request_rows = con.execute(f"SELECT r.id, r.source_id, {received_col}, r.status, r.review_state, r.summary_json, r.received_request, {source_expr} FROM requests r {'LEFT JOIN sources s ON r.source_id=s.id' if _falcon_table(con, 'sources') else ''}").fetchall()
        question_rows = con.execute("SELECT request_id, question_id, type, confidence, margin, numeric_value FROM questions").fetchall()
    except sqlite3.Error as exc:
        con.close()
        return {"ok": False, "schema": "falcon-jev-health/v1", "available": False, "status": "db_error", "db_path": redact_text(str(db_path)), "error": f"database query failed: {exc}", "agents": [], "anomalies": [], "anomaly_count": 0}
    finally:
        if con:
            con.close()
    by_request: dict[str, list[sqlite3.Row]] = {}
    for row in question_rows:
        by_request.setdefault(str(row["request_id"]), []).append(row)
    stats: dict[str, dict[str, Any]] = {}
    t0_cache: dict[str, float | None] = {}
    total_questions = 0
    for row in request_rows:
        agent = _falcon_agent(row["summary_json"], row["source_name"])
        if skill and agent != str(skill).strip().lower().replace("_", "-"):
            continue
        if agent not in t0_cache:
            t0_cache[agent] = _resolve_agent_t0_epoch(agent, skills_root=skills_root)
        t0_epoch = t0_cache[agent]
        is_post_t0 = _falcon_is_post_t0(row["received_at"], t0_epoch)
        item = stats.setdefault(
            agent,
            {
                "agent": agent,
                "t0_epoch": t0_epoch,
                "total_requests": 0,
                "post_t0_requests": 0,
                "historical_question_count_before_t0": 0,
                "rejected_count": 0,
                "post_t0_rejected": 0,
                "historical_rejected_before_t0": 0,
                "error_codes": {},
                "historical_error_codes": {},
                "rejected_question_ids": set(),
                "rejected_by_question": {},
                "noul": {},
                "choice": {},
                "request_ids": [],
            },
        )
        item["total_requests"] += 1
        item["post_t0_requests"] += int(is_post_t0)
        item["request_ids"].append(str(row["id"]))
        request_questions = _falcon_request_questions(row["received_request"])
        current_questions = by_request.get(str(row["id"]), [])
        total_questions += len(current_questions)
        if str(row["status"] or "").lower() == "rejected":
            summary = _falcon_json(row["summary_json"])
            error_code = summary.get("errorCode") if isinstance(summary, dict) else None
            error_code = str(error_code or "unknown_rejected")
            if is_post_t0:
                item["rejected_count"] += 1
                item["post_t0_rejected"] += 1
                item["error_codes"][error_code] = int(item["error_codes"].get(error_code, 0)) + 1
                item["rejected_question_ids"].update(request_questions)
                item["rejected_question_ids"].update(str(q["question_id"]) for q in current_questions if q["question_id"] is not None)
                for question_id in set(request_questions) | {str(q["question_id"]) for q in current_questions if q["question_id"] is not None}:
                    item["rejected_by_question"][question_id] = int(item["rejected_by_question"].get(question_id, 0)) + 1
            else:
                item["historical_rejected_before_t0"] += 1
                item["historical_error_codes"][error_code] = int(item["historical_error_codes"].get(error_code, 0)) + 1
        if not is_post_t0:
            item["historical_question_count_before_t0"] += len(current_questions)
            continue
        for question in current_questions:
            qid = str(question["question_id"])
            qtype = str(question["type"] or "").lower()
            if qtype == "noul":
                value = _falcon_number(question["numeric_value"])
                if value is not None:
                    q = item["noul"].setdefault(qid, {"sample_count": 0, "grey_count": 0})
                    q["sample_count"] += 1
                    q["grey_count"] += int(0.30 <= value <= 0.70)
            elif qtype == "choice":
                q = item["choice"].setdefault(qid, {"sample_count": 0, "margins": [], "confidences": []})
                q["sample_count"] += 1
                margin = _falcon_number(question["margin"])
                confidence = _falcon_number(question["confidence"])
                if margin is not None:
                    q["margins"].append(margin)
                if confidence is not None:
                    q["confidences"].append(confidence)
    agents: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    total_post_t0_rejected = 0
    total_historical_rejected = 0
    for agent, item in sorted(stats.items()):
        rejected_count = int(item["rejected_count"])
        hist_rejected = int(item["historical_rejected_before_t0"])
        total_post_t0_rejected += rejected_count
        total_historical_rejected += hist_rejected
        rejected = {
            "t0_epoch": item["t0_epoch"],
            "rejected_count": rejected_count,
            "post_t0_rejected": rejected_count,
            "historical_rejected_before_t0": hist_rejected,
            "total_requests": int(item["total_requests"]),
            "post_t0_requests": int(item["post_t0_requests"]),
            "rejected_rate": rejected_count / item["post_t0_requests"] if item["post_t0_requests"] else 0.0,
            "error_codes": dict(sorted(item["error_codes"].items())),
            "historical_error_codes": dict(sorted(item["historical_error_codes"].items())),
            "question_ids": sorted(item["rejected_question_ids"]),
            "by_question": {key: {"rejected_count": value} for key, value in sorted(item["rejected_by_question"].items())},
            "anomalous": rejected_count > 0,
        }
        noul_questions = []
        choice_questions = []
        for qid, q in sorted(item["noul"].items()):
            sample_count = int(q["sample_count"])
            grey_count = int(q["grey_count"])
            result = {"question_id": qid, "sample_count": sample_count, "grey_count": grey_count, "grey_rate": grey_count / sample_count if sample_count else 0.0, "anomalous": sample_count >= min_samples and (grey_count / sample_count if sample_count else 0.0) > grey_threshold}
            noul_questions.append(result)
            if result["anomalous"]:
                anomalies.append({"agent": agent, "question_id": qid, "anomaly_kind": "noul_grey_zone", **result})
        for qid, q in sorted(item["choice"].items()):
            margins = q["margins"]
            confidences = q["confidences"]
            result = {"question_id": qid, "sample_count": int(q["sample_count"]), "avg_margin": sum(margins) / len(margins) if margins else None, "avg_confidence": sum(confidences) / len(confidences) if confidences else None}
            result["anomalous"] = result["sample_count"] >= 1 and ((result["avg_margin"] is not None and result["avg_margin"] < 0.25) or (result["avg_confidence"] is not None and result["avg_confidence"] < 0.40))
            choice_questions.append(result)
            if result["anomalous"]:
                anomalies.append({"agent": agent, "question_id": qid, "anomaly_kind": "choice_low_discrimination", **result})
        if rejected["anomalous"]:
            anomalies.append({"agent": agent, "anomaly_kind": "rejected", **rejected})
        agent_report = {"agent": agent, "t0_epoch": item["t0_epoch"], "total_requests": int(item["total_requests"]), "post_t0_rejected": rejected_count, "historical_rejected_before_t0": hist_rejected, "rejected": rejected, "noul_grey_zone": {"questions": noul_questions, "anomalous_question_count": sum(1 for q in noul_questions if q["anomalous"])}, "choice_low_discrimination": {"questions": choice_questions, "anomalous_question_count": sum(1 for q in choice_questions if q["anomalous"])}, "anomaly_count": sum(1 for value in (rejected["anomalous"],) if value) + sum(1 for q in noul_questions if q["anomalous"]) + sum(1 for q in choice_questions if q["anomalous"])}
        agent_report.update(
            last_modified_epoch=item["t0_epoch"],
            post_t0_requests=item["post_t0_requests"],
            historical_question_count_before_t0=item["historical_question_count_before_t0"],
        )
        agents.append(agent_report)
    historical_questions = sum(item["historical_question_count_before_t0"] for item in stats.values())
    return {"ok": True, "schema": "falcon-jev-health/v1", "available": True, "status": "ok", "db_path": redact_text(str(db_path)), "request_count": sum(item["total_requests"] for item in stats.values()), "question_count": total_questions, "post_t0_question_count": total_questions - historical_questions, "historical_question_count_before_t0": historical_questions, "post_t0_rejected": total_post_t0_rejected, "historical_rejected_before_t0": total_historical_rejected, "min_samples": min_samples, "grey_threshold": grey_threshold, "agents": agents, "anomalies": redact_payload(anomalies), "anomaly_count": len(anomalies)}


def probe_falcon_jev_health(db_path: Path | str | None = None, *, min_samples: int = 5, grey_threshold: float = 0.25, skill: str | None = None, strict: bool = False, skills_root: Path | None = None) -> dict[str, Any]:
    """Read Falcon's SQLite database without invoking a model."""
    report = _falcon_health_report(db_path=_falcon_db_path(db_path), min_samples=max(1, int(min_samples)), grey_threshold=float(grey_threshold), skill=skill, skills_root=skills_root)
    if report.get("status") == "db_not_found" and not db_path and not strict:
        report["ok"] = True
        report["status"] = "unavailable"
    return report


def extract_falcon_jev_anomalies(db_path: Path | str | None = None, *, min_samples: int = 5, grey_threshold: float = 0.25, skill: str | None = None, limit: int = 5, skills_root: Path | None = None) -> dict[str, Any]:
    """Return redacted request samples associated with high-signal anomalies."""
    health = _falcon_health_report(db_path=_falcon_db_path(db_path), min_samples=max(1, int(min_samples)), grey_threshold=float(grey_threshold), skill=skill, skills_root=skills_root)
    if not health.get("available"):
        return {"ok": bool(health.get("status") == "unavailable"), "status": health.get("status"), "health": health, "samples": [], "anomalies": health.get("anomalies", [])}
    db_file = _falcon_db_path(db_path)
    try:
        con = _falcon_open(db_file)
        source_expr = "s.name AS source_name" if _falcon_table(con, "sources") else "'' AS source_name"
        rows = con.execute(f"SELECT r.*, {source_expr} FROM requests r {'LEFT JOIN sources s ON r.source_id=s.id' if _falcon_table(con, 'sources') else ''} ORDER BY r.id").fetchall()
        questions = con.execute("SELECT * FROM questions").fetchall()
        con.close()
    except sqlite3.Error as exc:
        return {"ok": False, "status": "db_error", "error": str(exc), "health": health, "samples": [], "anomalies": []}
    q_by_request: dict[str, list[dict[str, Any]]] = {}
    for row in questions:
        q_by_request.setdefault(str(row["request_id"]), []).append(dict(row))
    samples: list[dict[str, Any]] = []
    anomaly_agents = {str(item.get("agent")) for item in health.get("anomalies", []) if isinstance(item, Mapping)}
    watermarks = {item["agent"]: item.get("t0_epoch") for item in health.get("agents", [])}
    for row in rows:
        agent = _falcon_agent(row["summary_json"], row["source_name"])
        if agent not in anomaly_agents or (skill and agent != str(skill).strip().lower().replace("_", "-")):
            continue
        received_at = row["received_at"] if "received_at" in row.keys() else None
        if not _falcon_is_post_t0(received_at, watermarks.get(agent)):
            continue
        received = _falcon_json(row["received_request"])
        response = _falcon_json(row["upstream_response"])
        sample = {"request_id": str(row["id"]), "agent": agent, "status": row["status"], "received_request": received, "jev_state": received.get("state") if isinstance(received, dict) else None, "jev_questions": received.get("questions") if isinstance(received, dict) else {}, "mock_jev_response": response.get("answers", response) if isinstance(response, dict) else {}, "questions": q_by_request.get(str(row["id"]), [])}
        samples.append(redact_payload(sample))
    return {"ok": True, "status": "ok", "health": health, "anomalies": health.get("anomalies", []), "samples": samples[:max(0, int(limit))]}
