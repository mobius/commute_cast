from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import re
import tempfile
from datetime import UTC, date as date_value, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from .config import settings
from .db import get_profile, now_iso, session
from .feeds import fetch_feed, fetch_transcript, upsert_episodes
from .llm import chapterize_transcript, rank_episodes


logger = logging.getLogger(__name__)
MAX_SUBTITLE_CHARS = 120
MAX_SUBTITLE_SECONDS = 30
TIMED_TRANSCRIPT_RE = re.compile(
    r"^\[(\d+):(\d{2})(?:\.(\d+))?\]\s*(?:\{([^}]+)\}\s*)?(.+)$"
)
_pretranscription_task: asyncio.Task[None] | None = None
_pretranscription_status: dict[str, object] = {
    "running": False,
    "date": "",
    "total": 0,
    "completed": 0,
    "failed": 0,
    "current_episode_id": None,
}


def today_local() -> str:
    return datetime.now(ZoneInfo(settings.timezone)).date().isoformat()


def prune_analyzed_content(
    retention_days: int | None = None,
    reference_date: str | None = None,
) -> dict[str, object]:
    """Keep complete recommendation analysis for the most recent N calendar days."""
    days = max(1, retention_days or settings.analysis_retention_days)
    current = date_value.fromisoformat(reference_date or today_local())
    cutoff = (current - timedelta(days=days - 1)).isoformat()
    with session() as conn:
        old_episode_rows = conn.execute(
            "SELECT DISTINCT episode_id FROM recommendations WHERE recommendation_date < ?",
            (cutoff,),
        ).fetchall()
        old_episode_ids = [int(row["episode_id"]) for row in old_episode_rows]
        deleted = conn.execute(
            "DELETE FROM recommendations WHERE recommendation_date < ?",
            (cutoff,),
        ).rowcount
        cleared = 0
        if old_episode_ids:
            placeholders = ",".join("?" for _ in old_episode_ids)
            cleared = conn.execute(
                f"""
                UPDATE episodes SET transcript = '', chapters = ''
                WHERE id IN ({placeholders})
                  AND NOT EXISTS (
                    SELECT 1 FROM recommendations r WHERE r.episode_id = episodes.id
                  )
                """,
                old_episode_ids,
            ).rowcount
    return {
        "retention_days": days,
        "cutoff": cutoff,
        "recommendations_deleted": deleted,
        "episode_caches_cleared": cleared,
    }


def segment_transcript(raw_segments: list[dict[str, object]]) -> str:
    """Merge ASR fragments without ending a subtitle in the middle of a sentence."""
    sections: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    for item in raw_segments:
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        try:
            start = float(item["start"])
            end = float(item.get("end") if item.get("end") is not None else start + 3)
        except (KeyError, TypeError, ValueError):
            continue
        speaker = str(item.get("speaker") or "").strip()
        if current is None:
            current = {"start": start, "end": end, "text": text, "speaker": speaker}
            continue
        duration = end - float(current["start"])
        pause = start - float(current["end"])
        combined_length = len(str(current["text"])) + len(text)
        current_ends_sentence = bool(re.search(r'[。！？.!?][”’"\')\]】]*$', str(current["text"])))
        size_boundary = (
            duration > MAX_SUBTITLE_SECONDS
            or combined_length > MAX_SUBTITLE_CHARS
        )
        if (
            speaker != str(current.get("speaker") or "")
            or pause > 2
            # ASR occasionally emits long stretches without punctuation. The
            # hard boundary prevents those fragments becoming one giant cue.
            or size_boundary
        ):
            sections.append(current)
            current = {"start": start, "end": end, "text": text, "speaker": speaker}
        else:
            separator = "" if text[:1] in "，。！？,.!?;；:：" else " "
            current["text"] = f"{current['text']}{separator}{text}"
            current["end"] = end
            text_ends_sentence = bool(re.search(r'[。！？.!?][”’"\')\]】]*$', str(current["text"])))
            if end - float(current["start"]) >= 8 and text_ends_sentence:
                sections.append(current)
                current = None
    if current is not None:
        sections.append(current)

    lines = []
    previous_speaker = ""
    for section in sections:
        speaker = str(section.get("speaker") or "")
        text = str(section["text"]).strip()
        chunks: list[str] = []
        while len(text) > MAX_SUBTITLE_CHARS:
            window = text[: MAX_SUBTITLE_CHARS + 1]
            candidates = [
                window.rfind(mark)
                for mark in ("。", "！", "？", ".", "!", "?", "；", ";", "，", ",", " ")
            ]
            cut = max(candidates)
            if cut < MAX_SUBTITLE_CHARS // 2:
                cut = MAX_SUBTITLE_CHARS
            elif window[cut] != " ":
                cut += 1
            chunks.append(text[:cut].strip())
            text = text[cut:].strip()
        if text:
            chunks.append(text)

        section_start = float(section["start"])
        section_end = float(section["end"])
        total_chars = max(1, sum(len(chunk) for chunk in chunks))
        consumed_chars = 0
        for chunk in chunks:
            chunk_start = section_start + (
                (section_end - section_start) * consumed_chars / total_chars
            )
            marker = f"{{{speaker}}} " if speaker and speaker != previous_speaker else ""
            lines.append(
                f"[{int(chunk_start) // 60:02d}:{int(chunk_start) % 60:02d}] "
                f"{marker}{chunk}"
            )
            consumed_chars += len(chunk)
            if speaker:
                previous_speaker = speaker
    return "\n".join(lines)


def transcript_cues(transcript: str) -> list[dict[str, object]]:
    cues: list[dict[str, object]] = []
    active_speaker = ""
    for line in transcript.splitlines():
        match = TIMED_TRANSCRIPT_RE.match(line.strip())
        if not match:
            continue
        if match.group(4):
            active_speaker = match.group(4)
        start = int(match.group(1)) * 60 + int(match.group(2))
        if match.group(3):
            start += float(f"0.{match.group(3)}")
        cues.append({"start": start, "text": match.group(5).strip(), "speaker": active_speaker})
    for index, cue in enumerate(cues[:-1]):
        cue["end"] = cues[index + 1]["start"]
    return cues


def build_vercel_payload(date: str) -> dict[str, object]:
    with session() as conn:
        rows = conn.execute(
            """
            SELECT r.rank, r.score, r.reason, r.highlights,
                   e.id, e.podcast_title, e.title, e.description, e.audio_url,
                   e.image_url, e.duration_seconds, e.published_at, e.transcript, e.chapters
            FROM recommendations r JOIN episodes e ON e.id = r.episode_id
            WHERE r.recommendation_date = ? ORDER BY r.rank
            """,
            (date,),
        ).fetchall()
    return {
        "date": date,
        "episodes": [
            {
                "source_id": row["id"],
                "podcast_title": row["podcast_title"],
                "title": row["title"],
                "description": row["description"],
                "audio_url": row["audio_url"],
                "image_url": row["image_url"],
                "duration_seconds": row["duration_seconds"],
                "published_at": row["published_at"],
                "score": row["score"],
                "reason": row["reason"],
                "highlights": json.loads(row["highlights"] or "[]"),
                "transcript": transcript_cues(row["transcript"] or ""),
                "chapters": json.loads(row["chapters"] or "[]"),
            }
            for row in rows
        ],
    }


async def publish_daily_to_vercel(date: str | None = None) -> dict[str, object]:
    if not settings.vercel_publish_url or not settings.vercel_upload_secret:
        return {"published": False, "reason": "Vercel publishing is not configured"}
    payload = build_vercel_payload(date or today_local())
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15)) as client:
        response = await client.post(
            settings.vercel_publish_url,
            headers={"Authorization": f"Bearer {settings.vercel_upload_secret}"},
            json=payload,
        )
        response.raise_for_status()
    return {"published": True, **response.json()}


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
    prune_analyzed_content()
    start_pretranscription()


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


async def transcribe_episode(episode_id: int, force: bool = False) -> dict[str, object]:
    """Transcribe a selected episode on demand so voice discussion has full context."""
    with session() as conn:
        episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if not episode:
        raise ValueError("Episode not found")
    if episode["transcript"] and not force:
        chapters = await generate_chapters(episode)
        return {
            "episode_id": episode_id,
            "transcribed": True,
            "cached": True,
            "chapters": len(chapters),
        }

    limit = settings.max_audio_download_mb * 1024 * 1024
    audio = bytearray()
    content_type = "audio/mpeg"
    oversized_video = False
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15), follow_redirects=True) as client:
        async with client.stream("GET", episode["audio_url"]) as response:
            response.raise_for_status()
            declared = int(response.headers.get("content-length", "0") or 0)
            if declared > limit:
                content_type = response.headers.get("content-type", content_type).split(";", 1)[0]
                oversized_video = content_type.startswith("video/")
                if not oversized_video:
                    return {
                        "episode_id": episode_id,
                        "transcribed": False,
                        "reason": f"音频超过 {settings.max_audio_download_mb} MB 上限",
                    }
            if oversized_video:
                # Avoid buffering a multi-gigabyte video in memory. ffmpeg reads
                # the remote container and writes only a compact mono audio track.
                pass
            else:
                content_type = response.headers.get("content-type", content_type).split(";", 1)[0]
                async for chunk in response.aiter_bytes():
                    audio.extend(chunk)
                    if len(audio) > limit:
                        return {
                            "episode_id": episode_id,
                            "transcribed": False,
                            "reason": f"音频超过 {settings.max_audio_download_mb} MB 上限",
                        }
    if oversized_video:
        with tempfile.NamedTemporaryFile(suffix=".mp3") as extracted:
            process = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-loglevel", "error", "-y",
                "-i", str(episode["audio_url"]), "-vn", "-ac", "1", "-ar", "16000",
                "-b:a", "48k", extracted.name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), timeout=3600)
            except TimeoutError:
                process.kill()
                await process.wait()
                return {"episode_id": episode_id, "transcribed": False, "reason": "视频音轨提取超时"}
            if process.returncode != 0:
                detail = stderr.decode("utf-8", errors="replace").strip()[-300:]
                logger.error("Audio extraction failed for episode %s: %s", episode_id, detail)
                return {"episode_id": episode_id, "transcribed": False, "reason": "视频音轨提取失败"}
            extracted.seek(0)
            audio.extend(extracted.read())
        content_type = "audio/mpeg"
    extension = mimetypes.guess_extension(content_type) or ".mp3"
    files = {"file": (f"episode{extension}", bytes(audio), content_type)}
    if settings.local_voice_base_url:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(3600, connect=15), trust_env=False
        ) as client:
            response = await client.post(
                f"{settings.local_voice_base_url}/audio/transcriptions",
                data={"model": "whisper-large-v3-turbo"},
                files=files,
            )
            response.raise_for_status()
        body = response.json()
        segments = body.get("segments")
        transcript = (
            segment_transcript(segments)
            if isinstance(segments, list) and segments
            else str(body.get("timestamped_text") or body.get("text", "")).strip()
        )
        provider = "spark2"
    elif settings.openai_api_key:
        data = {"model": settings.openai_transcription_model, "response_format": "json"}
        headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=15)) as client:
            response = await client.post(
                "https://api.openai.com/v1/audio/transcriptions", headers=headers, data=data, files=files
            )
            response.raise_for_status()
        transcript = str(response.json().get("text", "")).strip()
        provider = "openai"
    else:
        return {"episode_id": episode_id, "transcribed": False, "reason": "未配置转录服务"}
    if not transcript:
        return {"episode_id": episode_id, "transcribed": False, "reason": "转录服务未返回文本"}
    with session() as conn:
        conn.execute("UPDATE episodes SET transcript = ? WHERE id = ?", (transcript, episode_id))
    episode["transcript"] = transcript
    chapters = await generate_chapters(episode)
    return {
        "episode_id": episode_id,
        "transcribed": True,
        "cached": False,
        "provider": provider,
        "characters": len(transcript),
        "chapters": len(chapters),
    }


async def generate_chapters(episode: dict[str, object]) -> list[dict[str, object]]:
    if episode.get("chapters"):
        try:
            cached = json.loads(str(episode["chapters"]))
            if isinstance(cached, list):
                return cached
        except json.JSONDecodeError:
            pass
    transcript = str(episode.get("transcript") or "")
    if not transcript:
        return []
    try:
        raw = await chapterize_transcript(
            transcript,
            str(episode.get("title") or ""),
            int(episode["duration_seconds"]) if episode.get("duration_seconds") else None,
        )
    except Exception:
        logger.exception("Chapter generation failed for episode %s", episode.get("id"))
        return []

    duration = int(episode["duration_seconds"]) if episode.get("duration_seconds") else None
    chapters: list[dict[str, object]] = []
    for item in raw:
        try:
            start = max(0, int(item.get("start_seconds", 0)))
        except (TypeError, ValueError):
            continue
        if duration and start >= duration:
            continue
        title = str(item.get("title") or "未命名章节").strip()[:80]
        summary = str(item.get("summary") or "").strip()[:240]
        if chapters and start <= int(chapters[-1]["start_seconds"]):
            continue
        chapters.append({"start_seconds": start, "title": title, "summary": summary})
    if chapters and int(chapters[0]["start_seconds"]) > 30:
        chapters.insert(0, {"start_seconds": 0, "title": "开场", "summary": "节目开场与话题引入。"})
    with session() as conn:
        conn.execute(
            "UPDATE episodes SET chapters = ? WHERE id = ?",
            (json.dumps(chapters, ensure_ascii=False), episode["id"]),
        )
    return chapters


async def pretranscribe_recommendations(date: str | None = None) -> None:
    """Warm the transcript cache for a day's recommendations, in ranking order."""
    recommendation_date = date or today_local()
    with session() as conn:
        rows = conn.execute(
            """
            SELECT e.id
            FROM recommendations r JOIN episodes e ON e.id = r.episode_id
            WHERE r.recommendation_date = ? AND (e.transcript = '' OR e.chapters = '')
            ORDER BY r.rank
            """,
            (recommendation_date,),
        ).fetchall()

    _pretranscription_status.update(
        running=True,
        date=recommendation_date,
        total=len(rows),
        completed=0,
        failed=0,
        current_episode_id=None,
    )
    try:
        for row in rows:
            episode_id = int(row["id"])
            _pretranscription_status["current_episode_id"] = episode_id
            try:
                result = await transcribe_episode(episode_id)
                if result.get("transcribed"):
                    _pretranscription_status["completed"] = int(_pretranscription_status["completed"]) + 1
                else:
                    _pretranscription_status["failed"] = int(_pretranscription_status["failed"]) + 1
                    logger.warning("Pre-transcription skipped episode %s: %s", episode_id, result.get("reason"))
            except Exception:
                _pretranscription_status["failed"] = int(_pretranscription_status["failed"]) + 1
                logger.exception("Pre-transcription failed for episode %s", episode_id)
    finally:
        _pretranscription_status["running"] = False
        _pretranscription_status["current_episode_id"] = None
    if settings.vercel_publish_url:
        try:
            await publish_daily_to_vercel(recommendation_date)
        except Exception:
            logger.exception("Publishing processed recommendations to Vercel failed")


def start_pretranscription(date: str | None = None) -> dict[str, object]:
    """Start one non-blocking transcript warm-up task per app process."""
    global _pretranscription_task
    if _pretranscription_task and not _pretranscription_task.done():
        return {**_pretranscription_status, "started": False}
    _pretranscription_task = asyncio.create_task(pretranscribe_recommendations(date))
    return {**_pretranscription_status, "started": True}


def pretranscription_status() -> dict[str, object]:
    return dict(_pretranscription_status)
