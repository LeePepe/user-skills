"""Deterministic Falcon Jev replay, redaction, and eval-drawer calibration."""
from __future__ import annotations

from datetime import date
import json
import math
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from .core_common import ROOT, _emit_json, _resolve_skill_dir
from .core_eval import _is_golden
from .core_routing import _json_value
from skill_runtime.cli_contract import redact_payload, redact_text

_CALIBRATION_CRITERIA = ["none", "low", "medium", "high"]
_CALIBRATION_TYPES = {"noul", "choice", "score"}
_CALIBRATION_DEFAULT_DB = Path.home() / "Library" / "Application Support" / "Falcon" / "falcon.sqlite"


def _calibration_number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _calibration_agent(summary: Any, source_name: Any) -> str:
    payload = _json_value(summary)
    metadata = payload.get("metadata") if isinstance(payload, dict) else {}
    value = metadata.get("X-Falcon-Agent") if isinstance(metadata, dict) else None
    value = value if str(value or "").strip() else source_name
    return str(value or "unknown").strip().lower().replace("_", "-").replace(" ", "-") or "unknown"


def _calibration_redact(value: Any) -> Any:
    return redact_payload(value)


def _calibration_open(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _calibration_samples(path: Path, *, source_name: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
    con = _calibration_open(path)
    try:
        has_sources = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sources'").fetchone() is not None
        join = "LEFT JOIN sources s ON r.source_id=s.id" if has_sources else ""
        source_expr = "s.name AS source_name" if has_sources else "'' AS source_name"
        rows = con.execute(f"SELECT r.*, {source_expr} FROM requests r {join} ORDER BY r.id").fetchall()
        questions = con.execute("SELECT * FROM questions").fetchall()
    finally:
        con.close()
    q_by_request: dict[str, list[dict[str, Any]]] = {}
    for row in questions:
        q_by_request.setdefault(str(row["request_id"]), []).append(dict(row))
    out: list[dict[str, Any]] = []
    for row in rows:
        agent = _calibration_agent(row["summary_json"], row["source_name"])
        if source_name and agent != str(source_name).strip().lower().replace("_", "-"):
            continue
        received = _json_value(row["received_request"])
        response = _json_value(row["upstream_response"])
        out.append(_calibration_redact({"request_id": str(row["id"]), "agent": agent, "status": row["status"], "received_request": received, "jev_state": received.get("state") if isinstance(received, dict) else None, "jev_questions": received.get("questions") if isinstance(received, dict) else {}, "mock_jev_response": response.get("answers", response) if isinstance(response, dict) else {}, "questions": q_by_request.get(str(row["id"]), [])}))
        if len(out) >= max(0, int(limit)):
            break
    return out


def _calibration_question_list(sample: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    questions = sample.get("jev_questions") or sample.get("questions", {})
    if isinstance(questions, dict):
        return [(str(key), value if isinstance(value, dict) else {}) for key, value in questions.items()]
    if isinstance(questions, list):
        return [(str(item.get("id") or item.get("question_id")), item) for item in questions if isinstance(item, dict) and (item.get("id") or item.get("question_id"))]
    return []


def _calibration_answer(sample: Mapping[str, Any], question_id: str) -> Any:
    answers = sample.get("mock_jev_response", sample.get("answers", {}))
    if isinstance(answers, Mapping):
        return answers.get(question_id)
    return None


def _calibration_choice_margin(answer: Any) -> float | None:
    if not isinstance(answer, Mapping):
        return None
    margin = _calibration_number(answer.get("margin"))
    if margin is not None:
        return margin
    probabilities = answer.get("probabilities")
    if isinstance(probabilities, Mapping):
        values = sorted((value for value in (_calibration_number(v) for v in probabilities.values()) if value is not None), reverse=True)
    elif isinstance(probabilities, list):
        values = sorted((value for value in (_calibration_number(v) for v in probabilities) if value is not None), reverse=True)
    else:
        values = []
    return values[0] - values[1] if len(values) >= 2 else None


def diagnose_jev_sample(sample: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Diagnose one redacted sample without calling Falcon or a model."""
    diagnoses: list[dict[str, Any]] = []
    answers = sample.get("mock_jev_response", sample.get("answers", {}))
    for question_id, question in _calibration_question_list(sample):
        qtype = str(question.get("type") or "").lower()
        criteria = question.get("criteria")
        if qtype == "score" and (not isinstance(criteria, list) or len(criteria) < 2 or not all(isinstance(item, str) and item.strip() for item in criteria)):
            diagnoses.append({"anomaly_kind": "rejected", "schema_error": "invalid_score", "question_id": question_id, "remediation": "Add an ordered non-empty criteria list such as ['none', 'low', 'medium', 'high'], or use type 'noul'."})
            continue
        if qtype not in _CALIBRATION_TYPES:
            diagnoses.append({"anomaly_kind": "rejected", "schema_error": "unsupported_question", "question_id": question_id, "remediation": "Use type 'noul', 'choice', or 'score'; do not send type 'number'."})
            continue
        answer = _calibration_answer(sample, question_id)
        if qtype == "noul":
            value = answer.get("noul", answer.get("value")) if isinstance(answer, Mapping) else answer
            number = _calibration_number(value)
            if number is not None and 0.30 <= number <= 0.70:
                diagnoses.append({"anomaly_kind": "noul_grey_zone", "question_id": question_id, "value": number, "fallback": "deterministic-fallback", "remediation": "Add a sharper rubric or route grey-zone answers through deterministic fallback."})
        elif qtype == "choice":
            confidence = answer.get("confidence") if isinstance(answer, Mapping) else None
            margin = _calibration_choice_margin(answer)
            confidence = _calibration_number(confidence)
            if (margin is not None and margin < 0.25) or (confidence is not None and confidence < 0.40):
                diagnoses.append({"anomaly_kind": "choice_low_discrimination", "question_id": question_id, "margin": margin, "confidence": confidence, "remediation": "Separate choice criteria or add a deterministic tie-breaker for low-discrimination answers."})
    if isinstance(answers, Mapping) and any(key in answers for key in ("choice", "noul", "score", "confidence")):
        try:
            from .core_routing import _trigger_decision
            decision, error = _trigger_decision(answers)
            diagnoses.append({"replay": decision, "replay_error": error})
        except (TypeError, ValueError):
            diagnoses.append({"replay": None, "replay_error": "unable to replay decision"})
    return diagnoses


def _calibration_case(sample: Mapping[str, Any], diagnosis: Mapping[str, Any], *, index: int) -> dict[str, Any]:
    compact = json.dumps(_calibration_redact(sample), ensure_ascii=False, separators=(",", ":"))
    kind = str(diagnosis.get("anomaly_kind") or "replay")
    return {"id": f"EV-JEV-{index:03d}", "title": f"Falcon Jev calibration: {kind}", "jev_request_id": sample.get("request_id"), "tags": ["jev-calibrate", kind], "cmd": ["python3", "skills/skill-contract/scripts/skill_contract.py", "calibrate-jev", "--replay-json", compact, "--json"], "expect_exit": 0, "expect_json_subset": {"ok": True, "anomaly_kind": kind}, "registered_at": date.today().isoformat()}


def _calibration_append(entries: list[dict[str, Any]], archived: list[dict[str, Any]], case: dict[str, Any]) -> tuple[bool, str | None]:
    existing = next((index for index, item in enumerate(entries) if item.get("id") == case.get("id") or (case.get("jev_request_id") and item.get("jev_request_id") == case.get("jev_request_id") and (set(item.get("tags") or []) & set(case.get("tags") or [])))), None)
    if existing is not None:
        entries[existing] = case
        return True, None
    if len(entries) >= 15:
        ordinary = [(index, item) for index, item in enumerate(entries) if not _is_golden(item)]
        if not ordinary:
            return False, "all_active_cases_are_golden"
        index, old = min(ordinary, key=lambda pair: (str(pair[1].get("registered_at", "")), str(pair[1].get("id", ""))))
        archived.append(entries.pop(index))
    entries.append(case)
    return True, None


def calibrate_jev(args: Any) -> int:
    replay_value = getattr(args, "replay_json", None)
    samples: list[dict[str, Any]] = []
    if replay_value:
        loaded = _json_value(replay_value)
        samples = [dict(item) for item in loaded] if isinstance(loaded, list) else [dict(loaded)] if isinstance(loaded, dict) else []
    else:
        db_value = getattr(args, "db_path", None)
        db_path = Path(db_value).expanduser() if db_value else _CALIBRATION_DEFAULT_DB
        if not db_path.is_file():
            payload = {"ok": False, "status": "db_not_found", "db_path": redact_text(str(db_path)), "error": f"database not found: {redact_text(str(db_path))}"}
            _emit_json(payload, args)
            return 1 if getattr(args, "strict", False) or db_value else 0
        try:
            samples = _calibration_samples(db_path, source_name=getattr(args, "source_name", None), limit=getattr(args, "limit", 5))
        except (OSError, sqlite3.Error, ValueError) as exc:
            _emit_json({"ok": False, "status": "db_error", "error": str(exc)}, args)
            return 1
    diagnoses: list[dict[str, Any]] = []
    for sample in samples[:max(0, int(getattr(args, "limit", 5)))]:
        for diagnosis in diagnose_jev_sample(_calibration_redact(sample)):
            item = {"request_id": sample.get("request_id"), "agent": sample.get("agent"), **diagnosis}
            diagnoses.append(_calibration_redact(item))
    payload: dict[str, Any] = {"ok": True, "schema": "skill-contract-jev-calibration/v1", "status": "ok", "samples": len(samples), "diagnoses": diagnoses, "anomaly_kind": next((item.get("anomaly_kind") for item in diagnoses if item.get("anomaly_kind")), None)}
    if getattr(args, "inject_eval", False):
        if not getattr(args, "skill", None):
            _emit_json({"ok": False, "error": "--skill is required with --inject-eval"}, args)
            return 1
        target = _resolve_skill_dir(args.skill, repo=getattr(args, "repo", None), create=False)
        drawer = target / "references" / "eval-cases.json"
        doc = json.loads(drawer.read_text(encoding="utf-8")) if drawer.is_file() else {"schema": "skill-eval-cases/v1", "version": 1, "active_cases": []}
        entries = [item for item in doc.get("active_cases", []) if isinstance(item, dict)]
        archived = [item for item in doc.get("archived_cases", []) if isinstance(item, dict)]
        injected: list[str] = []
        for index, diagnosis in enumerate(diagnoses, 1):
            if not diagnosis.get("anomaly_kind"):
                continue
            case = _calibration_case(samples[min(index - 1, len(samples) - 1)], diagnosis, index=index)
            added, reason = _calibration_append(entries, archived, case)
            if added:
                injected.append(case["id"])
            elif reason:
                payload.setdefault("skipped", []).append(reason)
        payload["injected"] = injected
        payload["active_cases"] = len(entries)
        if not getattr(args, "dry_run", False):
            doc["active_cases"] = entries
            doc["archived_cases"] = archived
            doc["updated"] = date.today().isoformat()
            drawer.parent.mkdir(parents=True, exist_ok=True)
            drawer.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _emit_json(payload, args)
    return 0
