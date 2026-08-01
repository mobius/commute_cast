from __future__ import annotations

import json
import base64
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl

from .config import settings
from .db import get_profile, init_db, now_iso, session
from .llm import chat_completion
from .services import (
    generate_recommendations,
    morning_job,
    pretranscription_status,
    publish_daily_to_vercel,
    prune_analyzed_content,
    refresh_feeds,
    start_pretranscription,
    today_local,
    transcribe_episode,
)


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)
scheduler = AsyncIOScheduler(timezone=settings.timezone)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    cleanup = prune_analyzed_content()
    logger.info("Analysis retention cleanup: %s", cleanup)
    scheduler.add_job(
        morning_job,
        CronTrigger(
            hour=settings.daily_hour,
            minute=settings.daily_minute,
            timezone=settings.timezone,
        ),
        id="morning-recommendations",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="CommuteCast", version="0.1.0", lifespan=lifespan)
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

VOICE_IDS = {
    "Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric",
    "Ryan", "Aiden", "Ono_Anna", "Sohee",
}


class ProfileUpdate(BaseModel):
    preferences: str = Field(min_length=3, max_length=8000)
    feed_urls: list[HttpUrl] = Field(default_factory=list, max_length=50)
    voice: str = Field(default="Vivian", pattern="^[A-Za-z][A-Za-z0-9_]{1,31}$")


class FeedbackCreate(BaseModel):
    episode_id: int
    action: str = Field(pattern="^(play|complete|skip|like|dislike)$")
    position_seconds: int | None = Field(default=None, ge=0)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    async def check_ai(endpoint) -> dict[str, Any]:
        error = ""
        ok = False
        headers = {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                response = await client.get(f"{endpoint.base_url}/models", headers=headers)
                response.raise_for_status()
                models = response.json().get("data", [])
                ok = not models or any(model.get("id") == endpoint.model for model in models)
        except Exception as exc:
            error = str(exc)
        return {
            "ok": ok,
            "provider": endpoint.provider,
            "model": endpoint.model,
            "error": error,
        }

    preprocess = await check_ai(settings.preprocess_ai)
    playback = await check_ai(settings.playback_ai)
    return {
        "status": "ok",
        "llm": preprocess,
        "ai": {"preprocess": preprocess, "playback": playback},
        "realtime_configured": bool(settings.local_voice_base_url),
        "next_run": scheduler.get_job("morning-recommendations").next_run_time.isoformat()
        if scheduler.running and scheduler.get_job("morning-recommendations")
        else None,
    }


@app.get("/api/config/public")
async def public_config() -> dict[str, Any]:
    return {
        "timezone": settings.timezone,
        "daily_time": f"{settings.daily_hour:02d}:{settings.daily_minute:02d}",
        "max_episode_minutes": settings.max_episode_minutes,
        "analysis_retention_days": settings.analysis_retention_days,
        "realtime_configured": bool(settings.local_voice_base_url),
        "realtime_model": settings.openai_realtime_model,
        "ai": {
            "preprocess": {
                "provider": settings.preprocess_ai.provider,
                "model": settings.preprocess_ai.model,
            },
            "playback": {
                "provider": settings.playback_ai.provider,
                "model": settings.playback_ai.model,
            },
        },
    }


@app.get("/api/profile")
async def profile_get() -> dict[str, Any]:
    with session() as conn:
        return get_profile(conn)


@app.put("/api/profile")
async def profile_put(payload: ProfileUpdate) -> dict[str, Any]:
    feed_urls = [str(url) for url in payload.feed_urls]
    if payload.voice not in VOICE_IDS:
        raise HTTPException(422, "不支持这个音色")
    with session() as conn:
        conn.execute(
            "UPDATE profile SET preferences = ?, feed_urls = ?, voice = ?, updated_at = ? WHERE id = 1",
            (payload.preferences.strip(), json.dumps(feed_urls, ensure_ascii=False), payload.voice, now_iso()),
        )
        return get_profile(conn)


def _decode_recommendation(row: dict[str, Any]) -> dict[str, Any]:
    row["highlights"] = json.loads(row.get("highlights") or "[]")
    return row


@app.get("/api/recommendations/dates")
async def recommendation_dates() -> dict[str, Any]:
    with session() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT recommendation_date
            FROM recommendations
            ORDER BY recommendation_date DESC
            LIMIT ?
            """,
            (settings.analysis_retention_days,),
        ).fetchall()
    return {
        "today": today_local(),
        "retention_days": settings.analysis_retention_days,
        "dates": [row["recommendation_date"] for row in rows],
    }


@app.get("/api/recommendations/today")
async def recommendations_today(
    date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
) -> dict[str, Any]:
    selected_date = date or today_local()
    with session() as conn:
        rows = conn.execute(
            """
            SELECT r.rank, r.score, r.reason, r.highlights,
                   e.id, e.podcast_title, e.title, e.description, e.audio_url, e.link,
                   e.image_url, e.published_at, e.duration_seconds,
                   CASE WHEN e.transcript != '' THEN 1 ELSE 0 END AS has_transcript
            FROM recommendations r JOIN episodes e ON e.id = r.episode_id
            WHERE r.recommendation_date = ? ORDER BY r.rank
            """,
            (selected_date,),
        ).fetchall()
    return {
        "date": selected_date,
        "today": today_local(),
        "recommendations": [_decode_recommendation(row) for row in rows],
    }


@app.post("/api/jobs/refresh")
async def refresh_now() -> dict[str, object]:
    return await refresh_feeds()


@app.post("/api/jobs/recommend")
async def recommend_now(force: bool = Query(default=True)) -> dict[str, object]:
    return await generate_recommendations(force=force)


@app.post("/api/jobs/morning")
async def morning_now() -> dict[str, object]:
    refreshed = await refresh_feeds()
    recommended = await generate_recommendations(force=True)
    cleanup = prune_analyzed_content()
    transcripts = start_pretranscription()
    return {
        "refresh": refreshed,
        "recommend": recommended,
        "cleanup": cleanup,
        "transcripts": transcripts,
    }


@app.post("/api/jobs/transcripts/today", status_code=202)
async def transcripts_today_start() -> dict[str, object]:
    return start_pretranscription()


@app.get("/api/jobs/transcripts/status")
async def transcripts_status() -> dict[str, object]:
    return pretranscription_status()


@app.post("/api/jobs/publish")
async def publish_now(date: str | None = Query(default=None)) -> dict[str, object]:
    return await publish_daily_to_vercel(date)


@app.post("/api/feedback", status_code=201)
async def feedback_create(payload: FeedbackCreate) -> dict[str, Any]:
    with session() as conn:
        exists = conn.execute("SELECT id FROM episodes WHERE id = ?", (payload.episode_id,)).fetchone()
        if not exists:
            raise HTTPException(404, "Episode not found")
        cursor = conn.execute(
            "INSERT INTO feedback(episode_id, action, position_seconds, created_at) VALUES(?, ?, ?, ?)",
            (payload.episode_id, payload.action, payload.position_seconds, now_iso()),
        )
    return {"id": cursor.lastrowid, "status": "recorded"}


@app.get("/api/episodes/{episode_id}")
async def episode_get(episode_id: int) -> dict[str, Any]:
    with session() as conn:
        row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Episode not found")
    return row


@app.get("/api/episodes/{episode_id}/transcript")
async def episode_transcript(episode_id: int) -> dict[str, Any]:
    with session() as conn:
        row = conn.execute(
            "SELECT transcript, transcript_url FROM episodes WHERE id = ?", (episode_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "Episode not found")
    return {
        "episode_id": episode_id,
        "available": bool(row["transcript"]),
        "transcript": row["transcript"],
        "source": "rss" if row["transcript_url"] else ("spark2" if row["transcript"] else ""),
    }


@app.get("/api/episodes/{episode_id}/chapters")
async def episode_chapters(episode_id: int) -> dict[str, Any]:
    with session() as conn:
        row = conn.execute("SELECT chapters FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Episode not found")
    try:
        chapters = json.loads(row["chapters"] or "[]")
    except json.JSONDecodeError:
        chapters = []
    return {"episode_id": episode_id, "available": bool(chapters), "chapters": chapters}


TIMESTAMP_RE = re.compile(r"^\[(\d+):(\d{2})\]")


def _nearby_transcript(transcript: str, position_seconds: int, window_seconds: int = 180) -> str:
    timed: list[tuple[int, str]] = []
    for line in transcript.splitlines():
        match = TIMESTAMP_RE.match(line)
        if match:
            timed.append((int(match.group(1)) * 60 + int(match.group(2)), line))
    if not timed:
        return transcript[:12000]
    nearby = [line for second, line in timed if abs(second - position_seconds) <= window_seconds]
    return "\n".join(nearby)[:12000]


def _episode_context(episode_id: int, position_seconds: int) -> tuple[dict[str, Any], str]:
    with session() as conn:
        episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        recommendation = conn.execute(
            "SELECT reason, highlights FROM recommendations WHERE episode_id = ? ORDER BY created_at DESC LIMIT 1",
            (episode_id,),
        ).fetchone()
    if not episode:
        raise HTTPException(404, "Episode not found")
    transcript = episode.get("transcript") or ""
    highlights = json.loads(recommendation["highlights"]) if recommendation else []
    context = (
        f"播客：{episode['podcast_title']}\n本期：{episode['title']}\n"
        f"当前播放位置：{position_seconds // 60:02d}:{position_seconds % 60:02d}\n"
        f"节目简介：{episode['description'][:5000]}\n"
        f"AI 推荐理由：{recommendation['reason'] if recommendation else '无'}\n"
        f"要点：{json.dumps(highlights, ensure_ascii=False)}\n"
        f"当前位置附近的逐字稿：\n{_nearby_transcript(transcript, position_seconds)}\n"
        f"完整逐字稿（可能截断）：\n{transcript[:26000]}"
    )
    return episode, context


@app.get("/api/episodes/{episode_id}/context")
async def episode_context(episode_id: int, position: int = Query(default=0, ge=0)) -> dict[str, Any]:
    _, context = _episode_context(episode_id, position)
    return {"episode_id": episode_id, "position_seconds": position, "context": context}


@app.post("/api/episodes/{episode_id}/transcribe")
async def episode_transcribe(episode_id: int, force: bool = Query(default=False)) -> dict[str, object]:
    try:
        return await transcribe_episode(episode_id, force=force)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        logger.error("Transcription API error: %s", exc.response.text[:1000])
        raise HTTPException(502, "转录服务拒绝了请求") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"转录服务不可达: {exc}") from exc


@app.post("/api/realtime/calls")
async def realtime_call(
    sdp: str = Form(...), episode_id: int = Form(...), position_seconds: int = Form(default=0)
) -> Response:
    if not settings.openai_api_key:
        raise HTTPException(503, "OPENAI_API_KEY is not configured")
    episode, context = _episode_context(episode_id, max(0, position_seconds))
    has_transcript = bool(episode.get("transcript"))
    instructions = (
        "你是用户的播客共同收听者和思辨伙伴。请使用自然中文回答，除非用户改用其他语言。"
        "回答通常控制在 20 秒内；先直接回应问题，再指出内容依据、可能的反例或值得追问之处。"
        "不要假装听到了未提供的音频。若逐字稿缺失，要明确说明你只能依据节目简介和 AI 摘要。"
        "用户可能在耳机中同时播放播客；不要被环境中泄漏的播客声音带偏。\n\n"
        f"逐字稿可用：{'是' if has_transcript else '否'}\n{context}"
    )
    session_config = {
        "type": "realtime",
        "model": settings.openai_realtime_model,
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "noise_reduction": {"type": "near_field"},
                "turn_detection": {
                    "type": "semantic_vad",
                    "eagerness": "auto",
                    "create_response": True,
                    "interrupt_response": True,
                },
            },
            "output": {"voice": settings.openai_realtime_voice, "speed": 1.05},
        },
        "instructions": instructions[:60000],
        "max_output_tokens": 500,
    }
    files = {
        "sdp": (None, sdp, "application/sdp"),
        "session": (None, json.dumps(session_config, ensure_ascii=False), "application/json"),
    }
    headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10)) as client:
            upstream = await client.post("https://api.openai.com/v1/realtime/calls", files=files, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Could not reach OpenAI Realtime API: {exc}") from exc
    if upstream.is_error:
        logger.error("Realtime API error %s: %s", upstream.status_code, upstream.text[:1000])
        return JSONResponse(
            status_code=upstream.status_code,
            content={"detail": "OpenAI Realtime API rejected the session", "upstream": upstream.text[:1000]},
        )
    return Response(content=upstream.content, media_type="application/sdp", status_code=201)


@app.post("/api/local-voice/discuss")
async def local_voice_discuss(
    audio: UploadFile,
    episode_id: int = Form(...),
    position_seconds: int = Form(default=0),
) -> dict[str, str]:
    _, context = _episode_context(episode_id, max(0, position_seconds))
    with session() as conn:
        selected_voice = get_profile(conn).get("voice") or "Vivian"
    language = "English" if selected_voice in {"Ryan", "Aiden"} else "Chinese"
    payload = await audio.read()
    if not payload:
        raise HTTPException(400, "没有收到录音")
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(180, connect=10), trust_env=False
        ) as client:
            transcription = await client.post(
                f"{settings.local_voice_base_url}/audio/transcriptions",
                files={"file": (audio.filename or "question.webm", payload, audio.content_type or "audio/webm")},
                data={"model": "whisper-large-v3-turbo"},
            )
            transcription.raise_for_status()
            question = str(transcription.json().get("text", "")).strip()
            if not question:
                raise HTTPException(422, "没有识别到清晰语音")
            answer = await chat_completion(
                settings.playback_ai,
                [
                    {
                        "role": "system",
                        "content": (
                            "你是用户的播客共同收听者和思辨伙伴。自然、简洁地回答，通常控制在20秒内。"
                            "先回应问题，再指出依据、反例或值得追问之处。只能依据提供的节目上下文。\n\n"
                            + context[:50000]
                        ),
                    },
                    {"role": "user", "content": question},
                ],
                max_tokens=400,
            )
            speech = await client.post(
                f"{settings.local_voice_base_url}/audio/speech",
                data={"input": answer, "model": "qwen3-tts", "voice": selected_voice, "language": language},
            )
            speech.raise_for_status()
    except httpx.HTTPError as exc:
        logger.exception("Local voice pipeline failed")
        raise HTTPException(502, f"本地语音链路不可用：{exc}") from exc
    return {
        "transcript": question,
        "answer": answer,
        "audio_base64": base64.b64encode(speech.content).decode("ascii"),
        "audio_type": "audio/wav",
    }
