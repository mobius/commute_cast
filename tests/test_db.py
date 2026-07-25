import json

from app.config import DEFAULT_PODCAST_FEEDS
from app.db import DEFAULT_PREFERENCES, get_profile, init_db, session


def test_init_db_creates_default_profile(tmp_path):
    path = tmp_path / "test.db"
    init_db(path)
    with session(path) as conn:
        profile = get_profile(conn)
    assert profile["preferences"] == DEFAULT_PREFERENCES
    assert profile["feed_urls"] == DEFAULT_PODCAST_FEEDS
    assert profile["voice"] == "zf_xiaobei"


def test_init_db_migrates_existing_profile_with_voice(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE profile(id INTEGER PRIMARY KEY, preferences TEXT NOT NULL, "
        "feed_urls TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO profile VALUES(1, 'keep me', '[]', 'now')")
    conn.commit()
    conn.close()

    init_db(path)

    with session(path) as conn:
        profile = get_profile(conn)
    assert profile["preferences"] == "keep me"
    assert profile["voice"] == "zf_xiaobei"


def test_episode_upsert_preserves_downloaded_transcript(tmp_path):
    from app.feeds import upsert_episodes

    path = tmp_path / "test.db"
    init_db(path)
    episode = {
        "feed_url": "https://example.com/feed",
        "guid": "episode-1",
        "podcast_title": "Show",
        "title": "Episode",
        "description": "Notes",
        "audio_url": "https://example.com/1.mp3",
        "link": "",
        "image_url": "",
        "published_at": "2026-07-19T00:00:00+00:00",
        "duration_seconds": 1200,
        "transcript_url": "",
    }
    with session(path) as conn:
        upsert_episodes(conn, [episode])
        conn.execute("UPDATE episodes SET transcript = 'saved transcript'")
        upsert_episodes(conn, [episode])
        row = conn.execute("SELECT transcript FROM episodes").fetchone()
    assert row["transcript"] == "saved transcript"
