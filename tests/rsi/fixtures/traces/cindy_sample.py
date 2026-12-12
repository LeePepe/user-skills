"""Sanitized RFC 2606 SQLite fixture generator for CindyCollectorAdapter."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def build_cindy_sample_db(db_path: Path) -> Path:
    """Create a synthetic Zero-PII Cindy SQLite database for collector tests."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY,
                repo_id TEXT,
                privacy_tier TEXT,
                scope_id TEXT,
                model_id TEXT,
                provider_family TEXT,
                reasoning_level TEXT,
                topic_cluster TEXT,
                turn_count INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER,
                started_at TEXT,
                ended_at TEXT
            );
            CREATE TABLE tool_events (
                call_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_json TEXT,
                is_error INTEGER DEFAULT 0,
                exit_code INTEGER,
                duration_ms INTEGER,
                occurred_at TEXT
            );
            """
        )
        conn.execute(
            """
            INSERT INTO sessions VALUES (
                'sess-cindy-001', 'repo-alpha', 'single_repo', 'repo_alpha',
                'gpt-5', 'openai', 'medium', 'refactor', 4, 900, 320,
                '2026-04-10T03:00:00Z', '2026-04-10T03:05:00Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO tool_events VALUES (
                'cindy-call-1', 'sess-cindy-001', 'read',
                '{"path": "skills/cindy-demo/SKILL.md", "note": "alice@example.com"}',
                0, 0, 12, '2026-04-10T03:01:00Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO tool_events VALUES (
                'cindy-call-2', 'sess-cindy-001', 'bash',
                '{"command": "python3 skills/cindy-demo/scripts/lint.py"}',
                1, 2, 44, '2026-04-10T03:02:00Z'
            )
            """
        )
        conn.commit()
    finally:
        conn.close()
    return db_path
