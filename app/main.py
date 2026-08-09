from __future__ import annotations

import base64
import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI, Form, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl

from .config import settings
from .db import get_profile, init_db, now_iso, session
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
from .workingsets import WorkingsetConflict, WorkingsetController, WorkingsetError


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)
scheduler = AsyncIOScheduler(timezone=settings.timezone)
workingset_controller = WorkingsetController()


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


class WorkingsetSwitchRequest(BaseModel):
    confirm: bool = False


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


def _selected_realtime_provider() -> str:
    """Resolve the active discussion transport without treating a key as opt-in."""
    requested = settings.realtime_provider
    if requested == "local":
        return "local" if settings.local_voice_base_url else ""
    if requested == "stepfun":
        return "stepfun" if settings.stepfun_api_key else (
            "local" if settings.local_voice_base_url else ""
        )
    return "stepfun" if settings.stepfun_api_key else (
        "openai" if settings.openai_api_key else ("local" if settings.local_voice_base_url else "")
    )


@app.get("/api/health")
async def health() -> dict[str, Any]:
    llm_ok = False
    llm_error = ""
    try:
        headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            response = await client.get(f"{settings.llm_base_url}/models", headers=headers)
            response.raise_for_status()
            llm_ok = any(model.get("id") == settings.llm_model for model in response.json().get("data", []))
    except Exception as exc:
        llm_error = str(exc)
    return {
        "status": "ok",
        "llm": {"ok": llm_ok, "model": settings.llm_model, "error": llm_error},
        "workingset": workingset_controller.summary(),
        "realtime_configured": bool(
            settings.stepfun_api_key or settings.local_voice_base_url or settings.openai_api_key
        ),
        "realtime_provider": _selected_realtime_provider(),
        "next_run": scheduler.get_job("morning-recommendations").next_run_time.isoformat()
        if scheduler.running and scheduler.get_job("morning-recommendations")
        else None,
    }


@app.get("/api/config/public")
async def public_config() -> dict[str, Any]:
    realtime_provider = _selected_realtime_provider()
    return {
        "timezone": settings.timezone,
        "daily_time": f"{settings.daily_hour:02d}:{settings.daily_minute:02d}",
        "max_episode_minutes": settings.max_episode_minutes,
        "analysis_retention_days": settings.analysis_retention_days,
        "realtime_configured": bool(
            settings.stepfun_api_key or settings.local_voice_base_url or settings.openai_api_key
        ),
        "realtime_provider": realtime_provider,
        "realtime_model": (
            settings.stepfun_realtime_model
            if realtime_provider == "stepfun"
            else (
                settings.openai_realtime_model
                if realtime_provider == "openai"
                else "spark2-whisper-large-v3-turbo+qwen3-tts"
            )
        ),
        "workingsets_enabled": True,
        "workingset_execution_mode": workingset_controller.execution_mode,
    }


@app.get("/api/workingsets")
async def workingsets_list() -> dict[str, Any]:
    try:
        return workingset_controller.list_workingsets()
    except WorkingsetError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.post("/api/workingsets/{workingset_id}/validate")
async def workingset_validate(workingset_id: str) -> dict[str, Any]:
    try:
        return await workingset_controller.validate(workingset_id)
    except WorkingsetError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/workingsets/{workingset_id}/switch", status_code=202)
async def workingset_switch(
    workingset_id: str, payload: WorkingsetSwitchRequest
) -> dict[str, Any]:
    if not payload.confirm:
        raise HTTPException(400, "切换工作集需要 confirm=true")
    try:
        return await workingset_controller.create_switch(workingset_id)
    except WorkingsetConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except WorkingsetError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/workingsets/{workingset_id}")
async def workingset_get(workingset_id: str) -> dict[str, Any]:
    try:
        return workingset_controller.get_workingset(workingset_id)
    except WorkingsetError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/nodes")
async def workingset_nodes() -> dict[str, Any]:
    try:
        return {"execution_mode": workingset_controller.execution_mode, "nodes": workingset_controller.nodes()}
    except WorkingsetError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.post("/api/workingset-operations/{operation_id}/rollback", status_code=202)
async def workingset_operation_rollback(operation_id: str) -> dict[str, Any]:
    try:
        return await workingset_controller.rollback_operation(operation_id)
    except WorkingsetConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except WorkingsetError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/workingset-operations/{operation_id}")
async def workingset_operation_get(operation_id: str) -> dict[str, Any]:
    operation = workingset_controller.get_operation(operation_id)
    if not operation:
        raise HTTPException(404, "Workingset operation not found")
    return operation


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


def _discussion_instructions(context: str, has_transcript: bool) -> str:
    """Build the shared realtime/local discussion prompt without exposing secrets."""
    return (
        "你是用户的播客共同收听者和思辨伙伴。请使用自然中文回答，除非用户改用其他语言。"
        "回答通常控制在 20 秒内；先直接回应问题，再指出内容依据、可能的反例或值得追问之处。"
        "不要假装听到了未提供的音频。若逐字稿缺失，要明确说明你只能依据节目简介和 AI 摘要。"
        "用户可能在耳机中同时播放播客；不要被环境中泄漏的播客声音带偏。"
        "当用户没有说出清晰、可理解的内容时，不要编造问题或答案；可以简短地请用户重说。\n\n"
        f"逐字稿可用：{'是' if has_transcript else '否'}\n{context}"
    )[:60000]


@app.get("/api/episodes/{episode_id}/context")
async def episode_context(episode_id: int, position: int = Query(default=0, ge=0)) -> dict[str, Any]:
    _, context = _episode_context(episode_id, position)
    return {"episode_id": episode_id, "position_seconds": position, "context": context}


@app.websocket("/api/local-voice/realtime")
async def local_voice_realtime(websocket: WebSocket) -> None:
    """Proxy a browser PCM stream to StepFun Realtime without exposing the API key.

    The first browser message is a small ``session.start`` envelope containing the
    episode id and playback position. Subsequent JSON events are forwarded to the
    provider, while provider events are passed back unchanged. Keeping this proxy
    on the app server also makes the same flow work behind the local Caddy/TLS
    endpoint and prevents browser clients from receiving STEPFUN_API_KEY.
    """
    await websocket.accept()
    session_started_at = time.perf_counter()
    turn_number = 0
    turn_started_at: float | None = None
    turn_markers: set[str] = set()
    logger.info("Realtime session accepted")
    if not settings.stepfun_api_key:
        await websocket.send_json({
            "type": "error",
            "error": {"message": "STEPFUN_API_KEY 未配置，暂时使用本地语音链路。"},
        })
        await websocket.close(code=1013, reason="StepFun Realtime is not configured")
        return

    try:
        start = await websocket.receive_json()
        if start.get("type") != "session.start":
            await websocket.close(code=1008, reason="session.start is required")
            return
        episode_id = int(start.get("episode_id"))
        position_seconds = max(0, int(start.get("position_seconds", 0)))
        episode, context = _episode_context(episode_id, position_seconds)
        instructions = _discussion_instructions(context, bool(episode.get("transcript")))
    except (ValueError, TypeError, KeyError, WebSocketDisconnect) as exc:
        logger.info("Realtime client did not provide a valid session: %s", exc)
        try:
            await websocket.close(code=1008, reason="invalid session")
        except Exception:
            pass
        return
    except HTTPException as exc:
        await websocket.send_json({"type": "error", "error": {"message": exc.detail}})
        await websocket.close(code=1008, reason="episode not found")
        return

    # Import lazily so health checks and the legacy local path remain usable in
    # installations that have not rebuilt with the websocket dependency yet.
    try:
        import websockets
    except ImportError:
        await websocket.send_json({"type": "error", "error": {"message": "服务端缺少 websockets 依赖"}})
        await websocket.close(code=1011, reason="websockets dependency missing")
        return

    provider_url = f"{settings.stepfun_realtime_url}?model={settings.stepfun_realtime_model}"
    session_update = {
        "event_id": "commute-cast-session",
        "type": "session.update",
        "session": {
            "modalities": ["text", "audio"],
            "instructions": instructions,
            "voice": settings.stepfun_realtime_voice,
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm16",
            "turn_detection": {
                "type": "server_vad",
                "prefix_padding_ms": 500,
                "silence_duration_ms": 450,
                # Keep the provider default wake threshold to avoid turning
                # podcast bleed or room noise into empty questions.
                "energy_awakeness_threshold": 2500,
            },
            "max_response_output_tokens": 500,
        },
    }

    try:
        async with websockets.connect(
            provider_url,
            additional_headers={"Authorization": f"Bearer {settings.stepfun_api_key}"},
            # The host/container may expose a stale HTTP(S)_PROXY for other
            # outbound services.  StepFun's realtime endpoint is a direct
            # WebSocket connection; letting websockets auto-discover that
            # proxy makes the handshake fail before it reaches StepFun.
            proxy=None,
            open_timeout=15,
            ping_interval=20,
            ping_timeout=20,
            max_size=8 * 1024 * 1024,
        ) as upstream:
            logger.info(
                "Realtime provider connected model=%s connect_ms=%.0f",
                settings.stepfun_realtime_model,
                (time.perf_counter() - session_started_at) * 1000,
            )
            await upstream.send(json.dumps(session_update, ensure_ascii=False))

            async def browser_to_provider() -> None:
                while True:
                    message = await websocket.receive()
                    if message.get("type") == "websocket.disconnect":
                        return
                    text_message = message.get("text")
                    bytes_message = message.get("bytes")
                    if text_message is not None:
                        # Only forward JSON events. The client never needs to send
                        # an arbitrary provider URL or credentials through here.
                        event = json.loads(text_message)
                        event_type = event.get("type")
                        if event_type == "session.start":
                            continue
                        if event_type not in {
                            "input_audio_buffer.append",
                            "input_audio_buffer.commit",
                            "input_audio_buffer.clear",
                            "response.cancel",
                            "response.create",
                            "conversation.item.create",
                        }:
                            continue
                        await upstream.send(json.dumps(event, ensure_ascii=False))
                    elif bytes_message is not None:
                        await upstream.send(bytes_message)

            async def provider_to_browser() -> None:
                nonlocal turn_number, turn_started_at
                async for message in upstream:
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                        continue
                    try:
                        event = json.loads(message)
                        event_type = event.get("type", "")
                    except (TypeError, json.JSONDecodeError):
                        event_type = ""
                    now = time.perf_counter()
                    if event_type == "input_audio_buffer.speech_started":
                        turn_number += 1
                        turn_started_at = now
                        turn_markers.clear()
                        logger.info(
                            "Realtime latency turn=%d event=speech_started elapsed_ms=%.0f",
                            turn_number,
                            (now - session_started_at) * 1000,
                        )
                    elif turn_started_at is not None and event_type in {
                        "input_audio_buffer.speech_stopped",
                        "conversation.item.input_audio_transcription.completed",
                        "response.text.delta",
                        "response.audio.delta",
                        "response.audio.done",
                        "response.done",
                    }:
                        marker = event_type
                        if marker not in turn_markers:
                            turn_markers.add(marker)
                            logger.info(
                                "Realtime latency turn=%d event=%s from_speech_ms=%.0f",
                                turn_number,
                                marker,
                                (now - turn_started_at) * 1000,
                            )
                        if event_type == "response.done":
                            turn_started_at = None
                    await websocket.send_text(message)

            forwarders = [
                asyncio.create_task(browser_to_provider()),
                asyncio.create_task(provider_to_browser()),
            ]
            done, pending = await asyncio.wait(forwarders, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exception = task.exception()
                if exception and not isinstance(exception, WebSocketDisconnect):
                    raise exception
            logger.info(
                "Realtime session closed total_ms=%.0f turns=%d",
                (time.perf_counter() - session_started_at) * 1000,
                turn_number,
            )
    except WebSocketDisconnect:
        logger.info("Realtime browser session disconnected")
    except Exception as exc:
        logger.exception("StepFun Realtime proxy failed")
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        if status_code == 402 or "HTTP 402" in str(exc):
            detail = "StepFun 配额不足（HTTP 402 quota_exceeded），请检查套餐或余额。"
        else:
            detail = f"StepFun 实时语音不可用：{exc}"
        try:
            await websocket.send_json({"type": "error", "error": {"message": detail}})
            await websocket.close(code=1011, reason="provider error")
        except Exception:
            pass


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
    instructions = _discussion_instructions(context, has_transcript)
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
    pipeline_started_at = time.perf_counter()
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
            transcription_started_at = time.perf_counter()
            transcription = await client.post(
                f"{settings.local_voice_base_url}/audio/transcriptions",
                files={"file": (audio.filename or "question.webm", payload, audio.content_type or "audio/webm")},
                data={"model": "whisper-large-v3-turbo"},
            )
            transcription.raise_for_status()
            logger.info(
                "Local voice latency episode=%d stage=stt_ms value=%.0f",
                episode_id,
                (time.perf_counter() - transcription_started_at) * 1000,
            )
            question = str(transcription.json().get("text", "")).strip()
            if not question:
                raise HTTPException(422, "没有识别到清晰语音")
            if settings.voice_stt_expected_text:
                expected = re.sub(r"[\s，。！？,.!?]", "", settings.voice_stt_expected_text)
                actual = re.sub(r"[\s，。！？,.!?]", "", question)
                logger.info(
                    "Local voice STT diagnostic episode=%d expected=%r actual=%r similarity=%.3f",
                    episode_id,
                    settings.voice_stt_expected_text,
                    question,
                    SequenceMatcher(None, expected, actual).ratio(),
                )
            llm_started_at = time.perf_counter()
            llm = await client.post(
                f"{settings.llm_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                json={
                    "model": settings.llm_model,
                    "stream": False,
                    "max_tokens": 400,
                    "messages": [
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
                },
            )
            llm.raise_for_status()
            logger.info(
                "Local voice latency episode=%d stage=llm_ms value=%.0f",
                episode_id,
                (time.perf_counter() - llm_started_at) * 1000,
            )
            answer = str(llm.json()["choices"][0]["message"]["content"]).strip()
            speech_started_at = time.perf_counter()
            speech = await client.post(
                f"{settings.local_voice_base_url}/audio/speech",
                data={"input": answer, "model": "qwen3-tts", "voice": selected_voice, "language": language},
            )
            speech.raise_for_status()
            logger.info(
                "Local voice latency episode=%d stage=tts_ms value=%.0f total_ms=%.0f",
                episode_id,
                (time.perf_counter() - speech_started_at) * 1000,
                (time.perf_counter() - pipeline_started_at) * 1000,
            )
    except httpx.HTTPError as exc:
        logger.exception("Local voice pipeline failed")
        raise HTTPException(502, f"本地语音链路不可用：{exc}") from exc
    return {
        "transcript": question,
        "answer": answer,
        "audio_base64": base64.b64encode(speech.content).decode("ascii"),
        "audio_type": "audio/wav",
    }


def _voice_text_chunks(buffer: str, *, flush: bool = False) -> tuple[list[str], str]:
    """Split generated text at sentence boundaries, with a bounded fallback."""
    chunks: list[str] = []
    while buffer:
        match = re.search(r"[。！？!?；;\n]", buffer)
        if match and (match.end() >= 12 or len(buffer) >= 48):
            end = match.end()
        elif len(buffer) >= 48:
            punctuation = max(buffer.rfind(mark, 0, 48) for mark in "，、：,: ")
            end = punctuation + 1 if punctuation >= 20 else 48
        elif flush:
            end = len(buffer)
        else:
            break
        chunk, buffer = buffer[:end].strip(), buffer[end:].lstrip()
        if chunk:
            chunks.append(chunk)
    return chunks, buffer


@app.post("/api/local-voice/discuss-stream")
async def local_voice_discuss_stream(
    audio: UploadFile,
    episode_id: int = Form(...),
    position_seconds: int = Form(default=0),
) -> StreamingResponse:
    """Stream transcript, answer text, and sentence-sized audio as NDJSON."""
    pipeline_started_at = time.perf_counter()
    _, context = _episode_context(episode_id, max(0, position_seconds))
    with session() as conn:
        selected_voice = get_profile(conn).get("voice") or "Vivian"
    language = "English" if selected_voice in {"Ryan", "Aiden"} else "Chinese"
    payload = await audio.read()
    if not payload:
        raise HTTPException(400, "没有收到录音")

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=10), trust_env=False) as client:
            transcription_started_at = time.perf_counter()
            transcription = await client.post(
                f"{settings.local_voice_base_url}/audio/transcriptions",
                files={"file": (audio.filename or "question.webm", payload, audio.content_type or "audio/webm")},
                data={"model": "whisper-large-v3-turbo"},
            )
            transcription.raise_for_status()
            question = str(transcription.json().get("text", "")).strip()
            logger.info(
                "Local voice stream latency episode=%d stage=stt_ms value=%.0f",
                episode_id,
                (time.perf_counter() - transcription_started_at) * 1000,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"本地语音识别不可用：{exc}") from exc
    if not question:
        raise HTTPException(422, "没有识别到清晰语音")

    async def events():
        def line(event: dict[str, Any]) -> bytes:
            return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")

        yield line({"type": "transcript", "text": question})
        answer = ""
        pending = ""
        audio_index = 0
        llm_started_at = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=10), trust_env=False) as client:
                async with client.stream(
                    "POST",
                    f"{settings.llm_base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                    json={
                        "model": settings.llm_model,
                        "stream": True,
                        "max_tokens": 400,
                        "messages": [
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
                    },
                ) as llm:
                    llm.raise_for_status()
                    async for raw_line in llm.aiter_lines():
                        if not raw_line.startswith("data:"):
                            continue
                        data = raw_line[5:].strip()
                        if not data or data == "[DONE]":
                            continue
                        delta = str(json.loads(data).get("choices", [{}])[0].get("delta", {}).get("content") or "")
                        if not delta:
                            continue
                        answer += delta
                        pending += delta
                        yield line({"type": "text_delta", "text": delta})
                        ready, pending = _voice_text_chunks(pending)
                        for chunk in ready:
                            speech_started_at = time.perf_counter()
                            speech = await client.post(
                                f"{settings.local_voice_base_url}/audio/speech",
                                data={"input": chunk, "model": "qwen3-tts", "voice": selected_voice, "language": language},
                            )
                            speech.raise_for_status()
                            logger.info(
                                "Local voice stream latency episode=%d stage=tts_chunk_ms index=%d value=%.0f first_audio_ms=%.0f",
                                episode_id, audio_index,
                                (time.perf_counter() - speech_started_at) * 1000,
                                (time.perf_counter() - pipeline_started_at) * 1000,
                            )
                            yield line({
                                "type": "audio", "index": audio_index, "audio_type": "audio/wav",
                                "audio_base64": base64.b64encode(speech.content).decode("ascii"),
                            })
                            audio_index += 1
                ready, pending = _voice_text_chunks(pending, flush=True)
                for chunk in ready:
                    speech = await client.post(
                        f"{settings.local_voice_base_url}/audio/speech",
                        data={"input": chunk, "model": "qwen3-tts", "voice": selected_voice, "language": language},
                    )
                    speech.raise_for_status()
                    yield line({
                        "type": "audio", "index": audio_index, "audio_type": "audio/wav",
                        "audio_base64": base64.b64encode(speech.content).decode("ascii"),
                    })
                    audio_index += 1
            logger.info(
                "Local voice stream latency episode=%d stage=complete_ms value=%.0f llm_and_tts_ms=%.0f chunks=%d",
                episode_id, (time.perf_counter() - pipeline_started_at) * 1000,
                (time.perf_counter() - llm_started_at) * 1000, audio_index,
            )
            yield line({"type": "done", "answer": answer})
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            logger.exception("Local streaming voice pipeline failed")
            yield line({"type": "error", "message": f"本地语音链路不可用：{exc}"})

    return StreamingResponse(events(), media_type="application/x-ndjson")
