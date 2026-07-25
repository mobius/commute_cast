from __future__ import annotations

import json
import logging
import mimetypes
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from .config import settings
from .db import get_profile, now_iso, session
from .feeds import fetch_feed, fetch_transcript, upsert_episodes
from .llm import rank_episodes


logger = logging.getLogger(__name__)


def today_local() -> str:
    return datetime.now(ZoneInfo(settings.timezone)).date().isoformat()


async def refresh_feeds() -> dict[str, object]:
    with session() as conn:
        feed_urls = get_profile(conn)["feed_urls"]
    total = 0
    errors: list[str] = []
    async with httpx.AsyncClient(headers={"User-Agent": "CommuteCast/0.1"}) as client:
        for feed_url in feed_urls:
            try:
                episodes = await fetch_feed(feed_url, client)
                with session() as conn:
                    total += upsert_episodes(conn, episodes)
            except Exception as exc:  # one broken feed must not block the morning list
                logger.exception("Failed to refresh %s", feed_url)
                errors.append(f"{feed_url}: {exc}")
    return {"feeds": len(feed_urls), "episodes_seen": total, "errors": errors}


async def _hydrate_transcripts(candidates: list[dict[str, object]]) -> None:
    async with httpx.AsyncClient(headers={"User-Agent": "CommuteCast/0.1"}) as client:
        for episode in candidates:
            if episode.get("transcript") or not episode.get("transcript_url"):
                continue
            try:
                transcript = await fetch_transcript(str(episode["transcript_url"]), client)
                with session() as conn:
                    conn.execute("UPDATE episodes SET transcript = ? WHERE id = ?", (transcript, episode["id"]))
                episode["transcript"] = transcript
            except Exception:
                logger.exception("Failed to fetch transcript for episode %s", episode["id"])


def _candidate_rows() -> list[dict[str, object]]:
    cutoff = (datetime.now(UTC) - timedelta(days=settings.candidate_lookback_days)).isoformat()
    with session() as conn:
        return conn.execute(
            """
            SELECT e.* FROM episodes e
            WHERE e.published_at >= ?
              AND e.duration_seconds >= 60
              AND NOT EXISTS (
                SELECT 1 FROM feedback f
                WHERE f.episode_id = e.id AND f.action = 'dislike'
              )
            ORDER BY e.published_at DESC
            LIMIT 100
            """,
            (cutoff,),
        ).fetchall()


def _recent_feedback() -> list[dict[str, object]]:
    with session() as conn:
        return conn.execute(
            """
            SELECT f.action, f.position_seconds, e.podcast_title, e.title
            FROM feedback f JOIN episodes e ON e.id = f.episode_id
            ORDER BY f.created_at DESC LIMIT 30
            """
        ).fetchall()


async def generate_recommendations(force: bool = False) -> dict[str, object]:
    date = today_local()
    with session() as conn:
        existing = conn.execute(
            "SELECT COUNT(*) AS count FROM recommendations WHERE recommendation_date = ?", (date,)
        ).fetchone()["count"]
        profile = get_profile(conn)
    if existing and not force:
        return {"date": date, "count": existing, "cached": True}

    candidates = _candidate_rows()
    if not candidates:
        return {"date": date, "count": 0, "cached": False, "warning": "没有可推荐的新节目"}
    await _hydrate_transcripts(candidates[:12])
    try:
        ranked = await rank_episodes(candidates, profile["preferences"], _recent_feedback())
    except Exception:
        logger.exception("LLM ranking failed; using deterministic fallback")
        ranked = [
            {
                "episode_id": row["id"],
                "score": 0.5,
                "reason": "本地模型暂时不可用；按发布时间生成的临时推荐。",
                "highlights": [],
            }
            for row in candidates[: settings.recommendation_count]
        ]

    valid_ids = {row["id"] for row in candidates}
    clean: list[dict[str, object]] = []
    for item in ranked:
        try:
            episode_id = int(item.get("episode_id", 0))
            score = min(1.0, max(0.0, float(item.get("score", 0.5))))
        except (TypeError, ValueError):
            continue
        if episode_id not in valid_ids or any(row["episode_id"] == episode_id for row in clean):
            continue
        clean.append(
            {
                "episode_id": episode_id,
                "score": score,
                "reason": str(item.get("reason", "AI 推荐"))[:1000],
                "highlights": item.get("highlights", []) if isinstance(item.get("highlights", []), list) else [],
            }
        )
        if len(clean) >= settings.recommendation_count:
            break
    with session() as conn:
        if force:
            conn.execute("DELETE FROM recommendations WHERE recommendation_date = ?", (date,))
        for rank, item in enumerate(clean, start=1):
            conn.execute(
                """
                INSERT OR REPLACE INTO recommendations(
                  recommendation_date, episode_id, rank, score, reason, highlights, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    date,
                    item["episode_id"],
                    rank,
                    item["score"],
                    item["reason"],
                    json.dumps(item["highlights"], ensure_ascii=False),
                    now_iso(),
                ),
            )
    await notify_daily(len(clean))
    return {"date": date, "count": len(clean), "cached": False}


async def morning_job() -> None:
    await refresh_feeds()
    await generate_recommendations(force=True)


async def notify_daily(count: int) -> None:
    if not settings.ntfy_url or count <= 0:
        return
    headers = {
        "Title": "CommuteCast 今日推荐",
        "Click": settings.public_base_url,
        "Tags": "headphones,sunrise",
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(settings.ntfy_url, headers=headers, content=f"已为你筛选 {count} 个播客候选。")
    except Exception:
        logger.exception("Failed to send ntfy notification")


async def transcribe_episode(episode_id: int) -> dict[str, object]:
    """Transcribe a selected episode on demand so voice discussion has full context."""
    if not settings.openai_api_key:
        return {"episode_id": episode_id, "transcribed": False, "reason": "OPENAI_API_KEY 未配置"}
    with session() as conn:
        episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if not episode:
        raise ValueError("Episode not found")
    if episode["transcript"]:
        return {"episode_id": episode_id, "transcribed": True, "cached": True}

    limit = settings.max_audio_download_mb * 1024 * 1024
    audio = bytearray()
    content_type = "audio/mpeg"
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15), follow_redirects=True) as client:
        async with client.stream("GET", episode["audio_url"]) as response:
            response.raise_for_status()
            declared = int(response.headers.get("content-length", "0") or 0)
            if declared > limit:
                return {
                    "episode_id": episode_id,
                    "transcribed": False,
                    "reason": f"音频超过 {settings.max_audio_download_mb} MB 上限",
                }
            content_type = response.headers.get("content-type", content_type).split(";", 1)[0]
            async for chunk in response.aiter_bytes():
                audio.extend(chunk)
                if len(audio) > limit:
                    return {
                        "episode_id": episode_id,
                        "transcribed": False,
                        "reason": f"音频超过 {settings.max_audio_download_mb} MB 上限",
                    }
    extension = mimetypes.guess_extension(content_type) or ".mp3"
    files = {"file": (f"episode{extension}", bytes(audio), content_type)}
    data = {"model": settings.openai_transcription_model, "response_format": "json"}
    headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=15)) as client:
        response = await client.post(
            "https://api.openai.com/v1/audio/transcriptions", headers=headers, data=data, files=files
        )
        response.raise_for_status()
    transcript = str(response.json().get("text", "")).strip()
    if not transcript:
        return {"episode_id": episode_id, "transcribed": False, "reason": "转录服务未返回文本"}
    with session() as conn:
        conn.execute("UPDATE episodes SET transcript = ? WHERE id = ?", (transcript, episode_id))
    return {"episode_id": episode_id, "transcribed": True, "cached": False, "characters": len(transcript)}
