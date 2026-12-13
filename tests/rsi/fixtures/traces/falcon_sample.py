"""Sanitized RFC 2606 SQLite fixture generator for FalconJevCollector."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def build_falcon_sample_db(db_path: Path) -> Path:
    """Create a synthetic Zero-PII Falcon SQLite DB with sources/requests/questions/reviews."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE sources (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL
            );
            CREATE TABLE requests (
                id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL,
                skill_slug TEXT,
                latency_ms INTEGER DEFAULT 0,
                created_at TEXT
            );
            CREATE TABLE questions (
                id TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                question_type TEXT NOT NULL,
                fingerprint_key TEXT,
                result_label TEXT,
                confidence REAL,
                margin REAL,
                latency_ms INTEGER,
                created_at TEXT
            );
            CREATE TABLE reviews (
                id TEXT PRIMARY KEY,
                question_id TEXT NOT NULL,
                status TEXT NOT NULL,
                override_label TEXT,
                reviewed_at TEXT
            );
            """
        )
        conn.executemany(
            "INSERT INTO sources (id, name) VALUES (?, ?)",
            [
                ("src-pub", "public-demo-skill"),
                ("src-unk", "unregistered-internal-flow"),
            ],
        )
        conn.executemany(
            "INSERT INTO requests (id, source_id, skill_slug, latency_ms, created_at) VALUES (?, ?, ?, ?, ?)",
            [
                ("req-001", "src-pub", "public-demo-skill", 420, "2026-04-10T08:00:00Z"),
                ("req-002", "src-unk", "unregistered-internal-flow", 610, "2026-04-10T08:05:00Z"),
                ("req-003", "src-pub", "public-demo-skill", 390, "2026-04-10T08:10:00Z"),
            ],
        )
        conn.executemany(
            """
            INSERT INTO questions (
                id, request_id, question_type, fingerprint_key,
                result_label, confidence, margin, latency_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                # High confidence (0.91 >= 0.70, margin 0.45 >= 0.25), registered public skill
                ("q-001", "req-001", "choice", "fp-alpha", "pass", 0.91, 0.45, 420, "2026-04-10T08:00:01Z"),
                # Grey zone (0.55 in [0.30, 0.70)), unknown source -> MUST quarantine to work!
                ("q-002", "req-002", "noul", "fp-beta", "maybe", 0.55, 0.12, 610, "2026-04-10T08:05:01Z"),
                # Low confidence (0.18 < 0.30), registered public skill, overridden by owner
                ("q-003", "req-003", "score", "fp-gamma", "fail", 0.18, 0.05, 390, "2026-04-10T08:10:01Z"),
                # High confidence score but narrow margin (0.82 >= 0.70, margin 0.10 < 0.25) -> grey_zone!
                ("q-004", "req-001", "choice", "fp-delta", "pass", 0.82, 0.10, 310, "2026-04-10T08:12:01Z"),
            ],
        )
        conn.executemany(
            "INSERT INTO reviews (id, question_id, status, override_label, reviewed_at) VALUES (?, ?, ?, ?, ?)",
            [
                ("rev-1", "q-001", "confirmed", None, "2026-04-10T08:30:00Z"),
                ("rev-2", "q-003", "overridden", "pass", "2026-04-10T08:35:00Z"),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return db_path
