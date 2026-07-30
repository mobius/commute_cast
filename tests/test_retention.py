import json
from types import SimpleNamespace

from app.db import init_db, session


def test_prune_analyzed_content_keeps_latest_ten_days(tmp_path, monkeypatch):
    from app import db, services

    path = tmp_path / "retention.db"
    init_db(path)
    monkeypatch.setattr(db, "settings", SimpleNamespace(database_path=path))
    monkeypatch.setattr(
        services,
        "settings",
        SimpleNamespace(
            database_path=path,
            analysis_retention_days=10,
            timezone="Asia/Shanghai",
        ),
    )

    with session(path) as conn:
        episode_ids = []
        for index in range(3):
            cursor = conn.execute(
                """
                INSERT INTO episodes(
                  feed_url, guid, podcast_title, title, audio_url, transcript, chapters
                ) VALUES(?, ?, 'Show', ?, ?, 'cached transcript', ?)
                """,
                (
                    "https://example.com/feed",
                    f"episode-{index}",
                    f"Episode {index}",
                    f"https://example.com/{index}.mp3",
                    json.dumps([{"start_seconds": 0, "title": "Start"}]),
                ),
            )
            episode_ids.append(cursor.lastrowid)
        for recommendation_date, episode_id in zip(
            ("2026-07-21", "2026-07-22", "2026-07-31"),
            episode_ids,
            strict=True,
        ):
            conn.execute(
                """
                INSERT INTO recommendations(
                  recommendation_date, episode_id, rank, score, reason, highlights, created_at
                ) VALUES(?, ?, 1, 0.9, 'reason', '[]', ?)
                """,
                (recommendation_date, episode_id, f"{recommendation_date}T00:00:00Z"),
            )

    result = services.prune_analyzed_content(
        retention_days=10,
        reference_date="2026-07-31",
    )

    assert result["cutoff"] == "2026-07-22"
    assert result["recommendations_deleted"] == 1
    with session(path) as conn:
        dates = [
            row["recommendation_date"]
            for row in conn.execute(
                "SELECT recommendation_date FROM recommendations ORDER BY recommendation_date"
            )
        ]
        episodes = conn.execute(
            "SELECT id, transcript, chapters FROM episodes ORDER BY id"
        ).fetchall()
    assert dates == ["2026-07-22", "2026-07-31"]
    assert episodes[0]["transcript"] == ""
    assert episodes[0]["chapters"] == ""
    assert episodes[1]["transcript"] == "cached transcript"
    assert episodes[2]["transcript"] == "cached transcript"
