from datetime import UTC, datetime
from types import SimpleNamespace

from app.db import init_db, session
from app.feeds import upsert_episodes


def test_candidate_rows_keeps_long_episodes(tmp_path, monkeypatch):
    from app import db, services

    path = tmp_path / "test.db"
    init_db(path)
    monkeypatch.setattr(db, "settings", SimpleNamespace(database_path=path))
    monkeypatch.setattr(
        services,
        "settings",
        SimpleNamespace(database_path=path, candidate_lookback_days=14),
    )
    episode = {
        "feed_url": "https://example.com/feed",
        "guid": "long-episode",
        "podcast_title": "Long Show",
        "title": "Deep Dive",
        "description": "A long episode",
        "audio_url": "https://example.com/long.mp3",
        "link": "",
        "image_url": "",
        "published_at": datetime.now(UTC).isoformat(),
        "duration_seconds": 4 * 60 * 60,
        "transcript_url": "",
    }
    with session(path) as conn:
        upsert_episodes(conn, [episode])

    candidates = services._candidate_rows()

    assert [item["guid"] for item in candidates] == ["long-episode"]
