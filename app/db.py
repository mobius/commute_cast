from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote

from .config import settings


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS profile (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  preferences TEXT NOT NULL,
  feed_urls TEXT NOT NULL DEFAULT '[]',
  voice TEXT NOT NULL DEFAULT 'Vivian',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  feed_url TEXT NOT NULL,
  guid TEXT NOT NULL,
  podcast_title TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  audio_url TEXT NOT NULL,
  link TEXT NOT NULL DEFAULT '',
  image_url TEXT NOT NULL DEFAULT '',
  published_at TEXT,
  duration_seconds INTEGER,
  transcript_url TEXT NOT NULL DEFAULT '',
  transcript TEXT NOT NULL DEFAULT '',
  chapters TEXT NOT NULL DEFAULT '',
  UNIQUE(feed_url, guid)
);

CREATE TABLE IF NOT EXISTS recommendations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  recommendation_date TEXT NOT NULL,
  episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
  rank INTEGER NOT NULL,
  score REAL NOT NULL,
  reason TEXT NOT NULL,
  highlights TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  UNIQUE(recommendation_date, episode_id)
);

CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
  action TEXT NOT NULL,
  position_seconds INTEGER,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_episodes_published ON episodes(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_recommendations_date ON recommendations(recommendation_date, rank);

CREATE TABLE IF NOT EXISTS workingset_runtime (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  active_id TEXT NOT NULL,
  previous_id TEXT,
  status TEXT NOT NULL DEFAULT 'idle',
  operation_id TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workingset_operations (
  id TEXT PRIMARY KEY,
  target_id TEXT NOT NULL,
  previous_id TEXT,
  action TEXT NOT NULL,
  status TEXT NOT NULL,
  phase TEXT NOT NULL,
  progress INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS workingset_operation_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL REFERENCES workingset_operations(id) ON DELETE CASCADE,
  phase TEXT NOT NULL,
  status TEXT NOT NULL,
  message TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workingset_operations_created
  ON workingset_operations(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_workingset_events_operation
  ON workingset_operation_events(operation_id, id);
"""


DEFAULT_PREFERENCES = (
    "我喜欢有深度、信息密度高、观点有依据的内容。优先投资、AI、科技、人生哲学、"
    "软件工程、科学、商业与创造力；中英文都可以，英文内容可重点推荐。"
    "避免标题党、重复新闻和纯广告。节目时长不限，由我自己选择。"
)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _dict_factory(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    return {column[0]: row[index] for index, column in enumerate(cursor.description)}


def connect(path: Path | None = None) -> sqlite3.Connection:
    db_path = path or settings.database_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    conn.row_factory = _dict_factory
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def session(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: Path | None = None) -> None:
    with session(path) as conn:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(profile)").fetchall()}
        if "voice" not in columns:
            conn.execute("ALTER TABLE profile ADD COLUMN voice TEXT NOT NULL DEFAULT 'Vivian'")
        episode_columns = {row["name"] for row in conn.execute("PRAGMA table_info(episodes)").fetchall()}
        if "chapters" not in episode_columns:
            conn.execute("ALTER TABLE episodes ADD COLUMN chapters TEXT NOT NULL DEFAULT ''")
        conn.execute(
            """
            UPDATE profile SET voice = 'Vivian'
            WHERE voice LIKE 'zf_%' OR voice LIKE 'zm_%'
               OR voice LIKE 'af_%' OR voice LIKE 'am_%'
               OR voice LIKE 'bf_%' OR voice LIKE 'bm_%'
            """
        )
        for episode in conn.execute(
            "SELECT id, audio_url FROM episodes WHERE audio_url LIKE '%anchor.fm/%/https%3A%2F%2F%'"
        ).fetchall():
            marker = "/https%3A%2F%2F"
            embedded = unquote("https%3A%2F%2F" + episode["audio_url"].split(marker, 1)[1])
            if embedded.startswith("https://"):
                conn.execute(
                    "UPDATE episodes SET audio_url = ? WHERE id = ?", (embedded, episode["id"])
                )
        row = conn.execute("SELECT id FROM profile WHERE id = 1").fetchone()
        if not row:
            conn.execute(
                "INSERT INTO profile(id, preferences, feed_urls, updated_at) VALUES(1, ?, ?, ?)",
                (DEFAULT_PREFERENCES, json.dumps(settings.podcast_feeds, ensure_ascii=False), now_iso()),
            )
        default_workingset = getattr(settings, "workingset_active", "deepseek-prod")
        conn.execute(
            """
            INSERT OR IGNORE INTO workingset_runtime
              (id, active_id, status, updated_at)
            VALUES (1, ?, 'idle', ?)
            """,
            (default_workingset, now_iso()),
        )
        conn.execute(
            """
            UPDATE workingset_operations
            SET status = 'interrupted', phase = 'failed',
                message = '应用在操作完成前重启',
                error = 'operation interrupted by application restart',
                updated_at = ?, finished_at = ?
            WHERE status IN ('queued', 'running')
            """,
            (now_iso(), now_iso()),
        )
        conn.execute(
            """
            UPDATE workingset_runtime
            SET status = CASE WHEN status = 'switching' THEN 'interrupted' ELSE status END,
                operation_id = CASE WHEN status = 'switching' THEN NULL ELSE operation_id END,
                updated_at = ?
            WHERE id = 1
            """,
            (now_iso(),),
        )


def get_profile(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM profile WHERE id = 1").fetchone()
    if not row:
        raise RuntimeError("Database has not been initialized")
    row["feed_urls"] = json.loads(row["feed_urls"])
    return row
