import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from app.db import init_db, now_iso, session
from app.feeds import upsert_episodes


def test_pretranscribe_recommendations_skips_cached_and_follows_rank(tmp_path, monkeypatch):
    from app import db, services

    path = tmp_path / "test.db"
    init_db(path)
    monkeypatch.setattr(db, "settings", SimpleNamespace(database_path=path))
    monkeypatch.setattr(services, "settings", SimpleNamespace(database_path=path))

    ids = []
    with session(path) as conn:
        for index in range(3):
            upsert_episodes(conn, [{
                "feed_url": "https://example.com/feed",
                "guid": f"episode-{index}",
                "podcast_title": "Test",
                "title": f"Episode {index}",
                "description": "",
                "audio_url": f"https://example.com/{index}.mp3",
                "link": "",
                "image_url": "",
                "published_at": datetime.now(UTC).isoformat(),
                "duration_seconds": 1800,
                "transcript_url": "",
            }])
            ids.append(conn.execute("SELECT id FROM episodes WHERE guid = ?", (f"episode-{index}",)).fetchone()["id"])
        conn.execute("UPDATE episodes SET transcript = 'cached' WHERE id = ?", (ids[1],))
        for rank, episode_id in enumerate(reversed(ids), start=1):
            conn.execute(
                """
                INSERT INTO recommendations(
                  recommendation_date, episode_id, rank, score, reason, highlights, created_at
                ) VALUES('2026-07-26', ?, ?, .9, 'test', '[]', ?)
                """,
                (episode_id, rank, now_iso()),
            )

    called = []

    async def fake_transcribe(episode_id):
        called.append(episode_id)
        return {"episode_id": episode_id, "transcribed": True}

    monkeypatch.setattr(services, "transcribe_episode", fake_transcribe)
    asyncio.run(services.pretranscribe_recommendations("2026-07-26"))

    assert called == [ids[2], ids[0]]
    assert services.pretranscription_status()["completed"] == 2
