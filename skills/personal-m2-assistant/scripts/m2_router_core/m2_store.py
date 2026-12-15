"""Local SQLite runtime cache & dual-lane SSOT isolation for personal-m2-assistant.

SSOT contract:
- Work lane (`group == "work-business"`) -> SSOT is `/work-board` (private GitHub Projects v2 via local 0600 config).
- Personal lane (`user-skills`, `personal-core-gateways`, `personal-products-home`, default) -> SSOT is `/linear-board` (Linear TIA).
- This SQLite database is strictly a local runtime cache & ephemeral index (never the SSOT, never touches Cindy internal database files).
- One-way privacy wall: work-lane rows are forbidden from being projected to Linear; personal-lane rows are forbidden from being projected to work-board.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from typing import Any

WORK_LANE = "work"
PERSONAL_LANE = "personal"
WORK_SSOT_BOARD = "work-board"
PERSONAL_SSOT_BOARD = "linear-board"
WORK_DOMAIN_GROUPS = frozenset({"work-business"})

DEFAULT_LEDGER_DB_PATH = Path.home() / ".agents" / "state" / "m2-ledger-cache.sqlite3"
DEFAULT_WORK_BOARD_CLI_PATH = Path.home() / "Development" / "job skills" / "work-board" / "scripts" / "work_board_cli.py"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS spaces (
    space_id TEXT PRIMARY KEY,
    topic_id TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL,
    ssot_board TEXT NOT NULL,
    ssot_ref TEXT NOT NULL DEFAULT '',
    repo TEXT NOT NULL DEFAULT '',
    summary_md TEXT NOT NULL DEFAULT '',
    locked_sections_json TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL DEFAULT 1,
    active_session_id TEXT NOT NULL DEFAULT '',
    transport TEXT NOT NULL DEFAULT '',
    context_pct REAL NOT NULL DEFAULT 0.0,
    needs_tidy INTEGER NOT NULL DEFAULT 0,
    device_id TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS space_archives (
    archive_id INTEGER PRIMARY KEY AUTOINCREMENT,
    space_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    summary_md TEXT NOT NULL,
    archived_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS assignments (
    assignment_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL DEFAULT '',
    slot_id TEXT NOT NULL DEFAULT '',
    space_id TEXT NOT NULL,
    lane TEXT NOT NULL,
    ssot_board TEXT NOT NULL,
    ssot_ref TEXT NOT NULL DEFAULT '',
    run_seq INTEGER NOT NULL DEFAULT 1,
    transport TEXT NOT NULL DEFAULT '',
    target_session_id TEXT NOT NULL DEFAULT '',
    session_url TEXT NOT NULL DEFAULT '',
    delivery_id TEXT NOT NULL DEFAULT '',
    delivery_state TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'planned',
    sub_prompt TEXT NOT NULL DEFAULT '',
    pow_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL,
    assignment_id TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL,
    ssot_board TEXT NOT NULL,
    ssot_ref TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'report',
    title TEXT NOT NULL,
    uri TEXT NOT NULL,
    source_session_url TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_key TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    space_id TEXT NOT NULL DEFAULT '',
    assignment_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    reaction_taken TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL,
    assignment_id TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL,
    ssot_board TEXT NOT NULL,
    ssot_ref TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',
    source_session_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    resolution TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    resolved_at REAL
);

CREATE INDEX IF NOT EXISTS idx_spaces_lane ON spaces(lane);
CREATE INDEX IF NOT EXISTS idx_assignments_lane_status ON assignments(lane, status);
CREATE INDEX IF NOT EXISTS idx_artifacts_lane_space ON artifacts(lane, space_id);
CREATE INDEX IF NOT EXISTS idx_decisions_lane_status ON decisions(lane, status);
"""


def _s(value: Any, default: str = "") -> str:
    txt = str(value or "").strip()
    return txt if txt else default


def _now_ts() -> float:
    return round(time.time(), 3)


def resolve_board_lane(
    topic_id: str = "",
    domain_map: dict[str, Any] | None = None,
    *,
    group: str = "",
    lane_hint: str = "",
) -> tuple[str, str]:
    """Deterministically resolve (lane, ssot_board) with work/personal isolation."""
    hint = _s(lane_hint).casefold()
    if hint == WORK_LANE:
        return WORK_LANE, WORK_SSOT_BOARD
    if hint == PERSONAL_LANE:
        return PERSONAL_LANE, PERSONAL_SSOT_BOARD

    grp = _s(group).casefold()
    if not grp and topic_id and isinstance(domain_map, dict):
        for item in domain_map.get("topics") or []:
            if isinstance(item, dict) and _s(item.get("topic_id")) == _s(topic_id):
                grp = _s(item.get("group")).casefold()
                break

    if grp in WORK_DOMAIN_GROUPS:
        return WORK_LANE, WORK_SSOT_BOARD
    return PERSONAL_LANE, PERSONAL_SSOT_BOARD


def assert_lane_isolation(target_board: str, lane: str) -> None:
    """Enforce one-way privacy wall: never cross-project work and personal records."""
    b = _s(target_board).casefold()
    l = _s(lane).casefold()
    if l == WORK_LANE and b == PERSONAL_SSOT_BOARD:
        raise ValueError("PRIVACY_WALL_VIOLATION: work-lane record cannot be projected to linear-board")
    if l == PERSONAL_LANE and b == WORK_SSOT_BOARD:
        raise ValueError("PRIVACY_WALL_VIOLATION: personal-lane record cannot be projected to work-board")


def resolve_ledger_db_path(db_file: str | Path | None = None) -> Path:
    raw = _s(db_file) or _s(os.environ.get("M2_LEDGER_DB"))
    path = Path(raw).expanduser() if raw else DEFAULT_LEDGER_DB_PATH
    if path.name.startswith("cindy-") and path.suffix == ".db":
        raise ValueError(f"FORBIDDEN_DB_PATH: refusing to touch Cindy internal database {path}")
    return path


class M2LedgerStore:
    """Local SQLite runtime cache backing Spaces, Assignments, Library, Events, and Inbox."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = resolve_ledger_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)

    def _connect(self) -> Any:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return closing(conn)

    # --- Spaces ---
    def upsert_space(
        self,
        *,
        space_id: str,
        lane: str,
        ssot_board: str = "",
        topic_id: str = "",
        ssot_ref: str = "",
        repo: str = "",
        summary_md: str | None = None,
        locked_sections: list[str] | None = None,
        active_session_id: str | None = None,
        transport: str | None = None,
        context_pct: float | None = None,
        needs_tidy: bool | None = None,
        device_id: str = "",
    ) -> dict[str, Any]:
        board = _s(ssot_board) or (WORK_SSOT_BOARD if lane == WORK_LANE else PERSONAL_SSOT_BOARD)
        assert_lane_isolation(board, lane)
        now = _now_ts()
        with self._connect() as conn:
            cur = conn.execute("SELECT * FROM spaces WHERE space_id = ?", (space_id,))
            existing = cur.fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO spaces (
                        space_id, topic_id, lane, ssot_board, ssot_ref, repo,
                        summary_md, locked_sections_json, revision, active_session_id,
                        transport, context_pct, needs_tidy, device_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        space_id,
                        _s(topic_id, space_id),
                        lane,
                        board,
                        _s(ssot_ref),
                        _s(repo),
                        summary_md or "",
                        json.dumps(locked_sections or [], ensure_ascii=False),
                        _s(active_session_id),
                        _s(transport),
                        float(context_pct or 0.0),
                        1 if needs_tidy else 0,
                        _s(device_id),
                        now,
                    ),
                )
            else:
                new_summary = existing["summary_md"] if summary_md is None else summary_md
                new_locked = (
                    existing["locked_sections_json"]
                    if locked_sections is None
                    else json.dumps(locked_sections, ensure_ascii=False)
                )
                new_rev = int(existing["revision"]) + (1 if summary_md is not None and summary_md != existing["summary_md"] else 0)
                conn.execute(
                    """
                    UPDATE spaces SET
                        topic_id = ?, lane = ?, ssot_board = ?, ssot_ref = ?, repo = ?,
                        summary_md = ?, locked_sections_json = ?, revision = ?,
                        active_session_id = ?, transport = ?, context_pct = ?,
                        needs_tidy = ?, device_id = ?, updated_at = ?
                    WHERE space_id = ?
                    """,
                    (
                        _s(topic_id) or existing["topic_id"],
                        lane,
                        board,
                        _s(ssot_ref) or existing["ssot_ref"],
                        _s(repo) or existing["repo"],
                        new_summary,
                        new_locked,
                        new_rev,
                        existing["active_session_id"] if active_session_id is None else _s(active_session_id),
                        existing["transport"] if transport is None else _s(transport),
                        float(existing["context_pct"]) if context_pct is None else float(context_pct),
                        existing["needs_tidy"] if needs_tidy is None else (1 if needs_tidy else 0),
                        _s(device_id) or existing["device_id"],
                        now,
                        space_id,
                    ),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM spaces WHERE space_id = ?", (space_id,)).fetchone()
            return self._row_to_space(row)

    def get_space(self, space_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM spaces WHERE space_id = ?", (space_id,)).fetchone()
            return self._row_to_space(row) if row else None

    def list_spaces(self, *, lane: str = "all") -> list[dict[str, Any]]:
        with self._connect() as conn:
            if lane in {WORK_LANE, PERSONAL_LANE}:
                rows = conn.execute("SELECT * FROM spaces WHERE lane = ? ORDER BY updated_at DESC", (lane,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM spaces ORDER BY lane ASC, updated_at DESC").fetchall()
            return [self._row_to_space(r) for r in rows]

    def publish_space_summary(
        self,
        *,
        space_id: str,
        expected_revision: int,
        new_summary_md: str,
    ) -> dict[str, Any]:
        """Optimistically publish a compacted space summary, archiving the prior summary."""
        now = _now_ts()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM spaces WHERE space_id = ?", (space_id,)).fetchone()
            if row is None:
                return {"ok": False, "code": "SPACE_NOT_FOUND", "space_id": space_id}
            current_rev = int(row["revision"])
            if current_rev != int(expected_revision):
                return {
                    "ok": False,
                    "code": "TIDY_STALE_REVISION",
                    "space_id": space_id,
                    "expected_revision": expected_revision,
                    "current_revision": current_rev,
                }
            conn.execute(
                "INSERT INTO space_archives (space_id, revision, summary_md, archived_at) VALUES (?, ?, ?, ?)",
                (space_id, current_rev, row["summary_md"], now),
            )
            next_rev = current_rev + 1
            conn.execute(
                "UPDATE spaces SET summary_md = ?, revision = ?, needs_tidy = 0, updated_at = ? WHERE space_id = ?",
                (new_summary_md, next_rev, now, space_id),
            )
            conn.commit()
            return {
                "ok": True,
                "code": "TIDY_PUBLISHED",
                "space_id": space_id,
                "previous_revision": current_rev,
                "revision": next_rev,
                "previous_len": len(row["summary_md"]),
                "new_len": len(new_summary_md),
            }

    def list_space_archives(self, space_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM space_archives WHERE space_id = ? ORDER BY revision DESC",
                (space_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Assignments ---
    def upsert_assignment(
        self,
        *,
        assignment_id: str,
        space_id: str,
        lane: str,
        ssot_board: str = "",
        ssot_ref: str = "",
        plan_id: str = "",
        slot_id: str = "",
        run_seq: int = 1,
        transport: str = "",
        target_session_id: str = "",
        session_url: str = "",
        delivery_id: str = "",
        delivery_state: str = "",
        status: str = "planned",
        sub_prompt: str = "",
        pow_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        board = _s(ssot_board) or (WORK_SSOT_BOARD if lane == WORK_LANE else PERSONAL_SSOT_BOARD)
        assert_lane_isolation(board, lane)
        now = _now_ts()
        with self._connect() as conn:
            existing = conn.execute("SELECT pow_json FROM assignments WHERE assignment_id = ?", (assignment_id,)).fetchone()
            pow_text = (
                json.dumps(pow_payload, ensure_ascii=False)
                if pow_payload is not None
                else (existing["pow_json"] if existing else "{}")
            )
            conn.execute(
                """
                INSERT INTO assignments (
                    assignment_id, plan_id, slot_id, space_id, lane, ssot_board, ssot_ref,
                    run_seq, transport, target_session_id, session_url, delivery_id,
                    delivery_state, status, sub_prompt, pow_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(assignment_id) DO UPDATE SET
                    plan_id = excluded.plan_id,
                    slot_id = excluded.slot_id,
                    space_id = excluded.space_id,
                    lane = excluded.lane,
                    ssot_board = excluded.ssot_board,
                    ssot_ref = CASE WHEN excluded.ssot_ref != '' THEN excluded.ssot_ref ELSE assignments.ssot_ref END,
                    run_seq = excluded.run_seq,
                    transport = CASE WHEN excluded.transport != '' THEN excluded.transport ELSE assignments.transport END,
                    target_session_id = CASE WHEN excluded.target_session_id != '' THEN excluded.target_session_id ELSE assignments.target_session_id END,
                    session_url = CASE WHEN excluded.session_url != '' THEN excluded.session_url ELSE assignments.session_url END,
                    delivery_id = CASE WHEN excluded.delivery_id != '' THEN excluded.delivery_id ELSE assignments.delivery_id END,
                    delivery_state = CASE WHEN excluded.delivery_state != '' THEN excluded.delivery_state ELSE assignments.delivery_state END,
                    status = excluded.status,
                    sub_prompt = CASE WHEN excluded.sub_prompt != '' THEN excluded.sub_prompt ELSE assignments.sub_prompt END,
                    pow_json = excluded.pow_json,
                    updated_at = excluded.updated_at
                """,
                (
                    assignment_id,
                    _s(plan_id),
                    _s(slot_id),
                    space_id,
                    lane,
                    board,
                    _s(ssot_ref),
                    int(run_seq),
                    _s(transport),
                    _s(target_session_id),
                    _s(session_url),
                    _s(delivery_id),
                    _s(delivery_state),
                    _s(status, "planned"),
                    _s(sub_prompt),
                    pow_text,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM assignments WHERE assignment_id = ?", (assignment_id,)).fetchone()
            return self._row_to_assignment(row)

    def list_assignments(self, *, lane: str = "all", space_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if lane in {WORK_LANE, PERSONAL_LANE}:
            clauses.append("lane = ?")
            params.append(lane)
        if _s(space_id):
            clauses.append("space_id = ?")
            params.append(_s(space_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM assignments {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_assignment(r) for r in rows]

    # --- Artifacts (Library) ---
    def add_artifact(
        self,
        *,
        space_id: str,
        lane: str,
        title: str,
        uri: str,
        kind: str = "report",
        assignment_id: str = "",
        ssot_board: str = "",
        ssot_ref: str = "",
        source_session_url: str = "",
        verified: bool = False,
        artifact_id: str = "",
    ) -> dict[str, Any]:
        board = _s(ssot_board) or (WORK_SSOT_BOARD if lane == WORK_LANE else PERSONAL_SSOT_BOARD)
        assert_lane_isolation(board, lane)
        aid = _s(artifact_id) or hashlib.sha256(f"{lane}:{space_id}:{kind}:{uri}".encode("utf-8")).hexdigest()[:16]
        now = _now_ts()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO artifacts (
                    artifact_id, space_id, assignment_id, lane, ssot_board, ssot_ref,
                    kind, title, uri, source_session_url, verified, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(artifact_id) DO UPDATE SET
                    title = excluded.title,
                    assignment_id = CASE WHEN excluded.assignment_id != '' THEN excluded.assignment_id ELSE artifacts.assignment_id END,
                    ssot_ref = CASE WHEN excluded.ssot_ref != '' THEN excluded.ssot_ref ELSE artifacts.ssot_ref END,
                    source_session_url = CASE WHEN excluded.source_session_url != '' THEN excluded.source_session_url ELSE artifacts.source_session_url END,
                    verified = MAX(artifacts.verified, excluded.verified)
                """,
                (
                    aid,
                    space_id,
                    _s(assignment_id),
                    lane,
                    board,
                    _s(ssot_ref),
                    _s(kind, "report"),
                    _s(title, uri),
                    _s(uri),
                    _s(source_session_url),
                    1 if verified else 0,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM artifacts WHERE artifact_id = ?", (aid,)).fetchone()
            return self._row_to_artifact(row)

    def list_artifacts(self, *, lane: str = "all", space_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if lane in {WORK_LANE, PERSONAL_LANE}:
            clauses.append("lane = ?")
            params.append(lane)
        if _s(space_id):
            clauses.append("space_id = ?")
            params.append(_s(space_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM artifacts {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_artifact(r) for r in rows]

    # --- Events (Idempotent Reaction Dedup) ---
    def record_event_once(
        self,
        *,
        event_key: str,
        lane: str,
        kind: str,
        space_id: str = "",
        assignment_id: str = "",
        payload: dict[str, Any] | None = None,
        reaction_taken: str = "",
    ) -> bool:
        """Insert event_key if unseen. Returns True when inserted, False on duplicate."""
        now = _now_ts()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO events (
                    event_key, lane, space_id, assignment_id, kind, payload_json, reaction_taken, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_key,
                    lane,
                    _s(space_id),
                    _s(assignment_id),
                    _s(kind),
                    json.dumps(payload or {}, ensure_ascii=False),
                    _s(reaction_taken),
                    now,
                ),
            )
            conn.commit()
            return cur.rowcount == 1

    def count_events(self, *, assignment_id: str, kind: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM events WHERE assignment_id = ? AND kind = ?",
                (_s(assignment_id), _s(kind)),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    # --- Decisions (Owner Inbox) ---
    def enqueue_decision(
        self,
        *,
        space_id: str,
        lane: str,
        question: str,
        options: list[str] | None = None,
        assignment_id: str = "",
        ssot_board: str = "",
        ssot_ref: str = "",
        source_session_url: str = "",
        decision_id: str = "",
    ) -> dict[str, Any]:
        board = _s(ssot_board) or (WORK_SSOT_BOARD if lane == WORK_LANE else PERSONAL_SSOT_BOARD)
        assert_lane_isolation(board, lane)
        did = _s(decision_id) or hashlib.sha256(f"{lane}:{space_id}:{assignment_id}:{question}".encode("utf-8")).hexdigest()[:12]
        now = _now_ts()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO decisions (
                    decision_id, space_id, assignment_id, lane, ssot_board, ssot_ref,
                    question, options_json, source_session_url, status, resolution, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', ?)
                ON CONFLICT(decision_id) DO UPDATE SET
                    question = excluded.question,
                    options_json = excluded.options_json,
                    source_session_url = CASE WHEN excluded.source_session_url != '' THEN excluded.source_session_url ELSE decisions.source_session_url END
                """,
                (
                    did,
                    space_id,
                    _s(assignment_id),
                    lane,
                    board,
                    _s(ssot_ref),
                    _s(question),
                    json.dumps(options or [], ensure_ascii=False),
                    _s(source_session_url),
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM decisions WHERE decision_id = ?", (did,)).fetchone()
            return self._row_to_decision(row)

    def resolve_decision(self, decision_id: str, resolution: str) -> dict[str, Any] | None:
        now = _now_ts()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE decisions SET status = 'resolved', resolution = ?, resolved_at = ? WHERE decision_id = ?",
                (_s(resolution), now, _s(decision_id)),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM decisions WHERE decision_id = ?", (_s(decision_id),)).fetchone()
            return self._row_to_decision(row) if row else None

    def list_decisions(self, *, lane: str = "all", status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if lane in {WORK_LANE, PERSONAL_LANE}:
            clauses.append("lane = ?")
            params.append(lane)
        if _s(status) and status != "all":
            clauses.append("status = ?")
            params.append(_s(status))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM decisions {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_decision(r) for r in rows]

    # --- Row decoders ---
    @staticmethod
    def _row_to_space(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "space_id": row["space_id"],
            "topic_id": row["topic_id"],
            "lane": row["lane"],
            "ssot_board": row["ssot_board"],
            "ssot_ref": row["ssot_ref"],
            "repo": row["repo"],
            "summary_md": row["summary_md"],
            "locked_sections": json.loads(row["locked_sections_json"] or "[]"),
            "revision": int(row["revision"]),
            "active_session_id": row["active_session_id"],
            "transport": row["transport"],
            "context_pct": float(row["context_pct"]),
            "needs_tidy": bool(row["needs_tidy"]),
            "device_id": row["device_id"],
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _row_to_assignment(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "assignment_id": row["assignment_id"],
            "plan_id": row["plan_id"],
            "slot_id": row["slot_id"],
            "space_id": row["space_id"],
            "lane": row["lane"],
            "ssot_board": row["ssot_board"],
            "ssot_ref": row["ssot_ref"],
            "run_seq": int(row["run_seq"]),
            "transport": row["transport"],
            "target_session_id": row["target_session_id"],
            "session_url": row["session_url"],
            "delivery_id": row["delivery_id"],
            "delivery_state": row["delivery_state"],
            "status": row["status"],
            "sub_prompt": row["sub_prompt"],
            "pow": json.loads(row["pow_json"] or "{}"),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "artifact_id": row["artifact_id"],
            "space_id": row["space_id"],
            "assignment_id": row["assignment_id"],
            "lane": row["lane"],
            "ssot_board": row["ssot_board"],
            "ssot_ref": row["ssot_ref"],
            "kind": row["kind"],
            "title": row["title"],
            "uri": row["uri"],
            "source_session_url": row["source_session_url"],
            "verified": bool(row["verified"]),
            "created_at": float(row["created_at"]),
        }

    @staticmethod
    def _row_to_decision(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "decision_id": row["decision_id"],
            "space_id": row["space_id"],
            "assignment_id": row["assignment_id"],
            "lane": row["lane"],
            "ssot_board": row["ssot_board"],
            "ssot_ref": row["ssot_ref"],
            "question": row["question"],
            "options": json.loads(row["options_json"] or "[]"),
            "source_session_url": row["source_session_url"],
            "status": row["status"],
            "resolution": row["resolution"],
            "created_at": float(row["created_at"]),
            "resolved_at": row["resolved_at"],
        }


def sync_work_board_cache(
    store: M2LedgerStore,
    *,
    work_board_payload: list[dict[str, Any]] | dict[str, Any] | None = None,
    work_board_cli: str | Path | None = None,
    allow_live_pull: bool = False,
) -> dict[str, Any]:
    """Refresh local work-lane cache from `/work-board` SSOT without hardcoding private coordinates."""
    items: list[dict[str, Any]] = []
    source = "skipped"
    if work_board_payload is not None:
        source = "fixture"
        if isinstance(work_board_payload, list):
            items = [x for x in work_board_payload if isinstance(x, dict)]
        elif isinstance(work_board_payload, dict):
            raw = work_board_payload.get("items") or work_board_payload.get("issues") or []
            items = [x for x in raw if isinstance(x, dict)]
    elif allow_live_pull:
        cli_path = Path(_s(work_board_cli) or _s(os.environ.get("WORK_BOARD_CLI")) or str(DEFAULT_WORK_BOARD_CLI_PATH)).expanduser()
        if cli_path.is_file():
            try:
                proc = subprocess.run(
                    ["python3", str(cli_path), "pull", "--scope", "active", "--json"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parsed = json.loads(proc.stdout)
                    raw = parsed if isinstance(parsed, list) else (parsed.get("items") or parsed.get("issues") or [])
                    items = [x for x in raw if isinstance(x, dict)]
                    source = "work_board_cli"
            except (OSError, ValueError, subprocess.SubprocessError):
                source = "work_board_cli_unavailable"

    synced_spaces = 0
    synced_decisions = 0
    for item in items:
        issue_num = _s(item.get("number") or item.get("issue") or item.get("id"))
        title = _s(item.get("title"))
        status = _s(item.get("status"))
        space_id = _s(item.get("space_id") or item.get("topic_id") or item.get("project") or f"work-issue-{issue_num}")
        if not space_id:
            continue
        ssot_ref = f"work-board#{issue_num}" if issue_num else ""
        store.upsert_space(
            space_id=space_id,
            lane=WORK_LANE,
            ssot_board=WORK_SSOT_BOARD,
            ssot_ref=ssot_ref,
            summary_md=title if title else None,
        )
        synced_spaces += 1
        if "needs me" in status.casefold() or bool(item.get("needs_me")):
            store.enqueue_decision(
                space_id=space_id,
                lane=WORK_LANE,
                ssot_board=WORK_SSOT_BOARD,
                ssot_ref=ssot_ref,
                question=title or f"Work Board item {ssot_ref} needs Owner decision",
                options=["Approve / Advance", "Hold / Waiting", "Defer"],
                decision_id=f"wb-{issue_num}" if issue_num else "",
            )
            synced_decisions += 1

    return {
        "ok": True,
        "lane": WORK_LANE,
        "ssot_board": WORK_SSOT_BOARD,
        "source": source,
        "synced_spaces": synced_spaces,
        "synced_decisions": synced_decisions,
    }
