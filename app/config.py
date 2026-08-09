from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _optional_path(name: str) -> Path | None:
    value = os.getenv(name, "").strip()
    return Path(value) if value else None


def _csv(name: str) -> list[str]:
    return [item.strip() for item in os.getenv(name, "").split(",") if item.strip()]


DEFAULT_PODCAST_FEEDS = [
    "https://anchor.fm/s/f7cac464/podcast/rss",
    "https://feeds.megaphone.fm/ridehome",
    "https://feeds.npr.org/510325/podcast.xml",
    "https://feeds.simplecast.com/BA5QWI2p",
    "https://feeds.acast.com/public/shows/6758564a102e6d4448d19589",
    "https://rss.art19.com/the-daily-stoic",
    "https://feeds.megaphone.fm/QCD6036500916",
    "https://rss.art19.com/money-for-the-rest-of-us",
    "https://feeds.transistor.fm/acquired",
    "https://rss.libsyn.com/shows/254861/destinations/1928300.xml",
    "https://feeds.megaphone.fm/CLS2859450455",
    "https://apple.dwarkesh-podcast.workers.dev/feed.rss",
    "https://lexfridman.com/feed/podcast/",
    # AI and technology
    "https://feeds.simplecast.com/6HKOhNgS",
    "https://feeds.megaphone.fm/nopriors",
    "https://feeds.transistor.fm/practical-ai-machine-learning-data-science-llm",
    "https://feeds.megaphone.fm/RINTP3108857801",
    "https://rss.libsyn.com/shows/123267/destinations/727317.xml",
    "https://feeds.megaphone.fm/recodedecode",
    "https://feeds.simplecast.com/JGE3yC0V",
    # Investing and markets
    "https://rss.libsyn.com/shows/127327/destinations/763774.xml",
    "https://feeds.megaphone.fm/TCP6464651487",
    "https://www.omnycontent.com/d/playlist/e73c998e-6e60-432f-8610-ae210140c5b1/8a94442e-5a74-4fa2-8b8d-ae27003a8d6b/982f5071-765c-403d-969d-ae27003a8d83/podcast.rss",
    "https://www.omnycontent.com/d/playlist/e73c998e-6e60-432f-8610-ae210140c5b1/4e4cd910-40a1-4619-a5f3-ae2b0012ffff/5873a3cb-298f-40bc-b71f-ae2b0013000d/podcast.rss",
    # Philosophy, psychology, and ideas
    "https://feeds.megaphone.fm/theezrakleinshow",
    "https://feeds.megaphone.fm/FSMI7575968096",
    "https://feeds.simplecast.com/kwWc0lhf",
    "https://feeds.simplecast.com/AuAxH_Bf",
    "https://feeds.simplecast.com/wgl4xEgL",
    "https://rss.libsyn.com/shows/137081/destinations/850607.xml",
]


@dataclass(frozen=True)
class Settings:
    database_path: Path
    timezone: str
    daily_hour: int
    daily_minute: int
    max_episode_minutes: int
    recommendation_count: int
    candidate_lookback_days: int
    analysis_retention_days: int
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    openai_api_key: str
    openai_realtime_model: str
    openai_realtime_voice: str
    openai_transcription_model: str
    realtime_provider: str
    voice_stt_expected_text: str
    stepfun_api_key: str
    stepfun_realtime_url: str
    stepfun_realtime_model: str
    stepfun_realtime_voice: str
    local_voice_base_url: str
    max_audio_download_mb: int
    podcast_feeds: list[str]
    ntfy_url: str
    public_base_url: str
    vercel_publish_url: str
    vercel_upload_secret: str
    workingsets_config_path: Path | None
    workingset_active: str
    workingset_execution_mode: str
    workingset_gateway_url: str
    node_agent_timeout_seconds: float

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_path=Path(os.getenv("DATABASE_PATH", "data/commute-cast.db")),
            timezone=os.getenv("APP_TIMEZONE", "Asia/Shanghai"),
            daily_hour=_int("DAILY_HOUR", 8),
            daily_minute=_int("DAILY_MINUTE", 0),
            max_episode_minutes=_int("MAX_EPISODE_MINUTES", 30),
            recommendation_count=_int("RECOMMENDATION_COUNT", 5),
            candidate_lookback_days=_int("CANDIDATE_LOOKBACK_DAYS", 14),
            analysis_retention_days=max(1, _int("ANALYSIS_RETENTION_DAYS", 10)),
            llm_base_url=os.getenv("LLM_BASE_URL", "http://llm.local:8888/v1").rstrip("/"),
            llm_model=os.getenv("LLM_MODEL", "deepseek-v4-flash-dspark"),
            llm_api_key=os.getenv("LLM_API_KEY", "local"),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            openai_realtime_model=os.getenv("OPENAI_REALTIME_MODEL", "gpt-realtime"),
            openai_realtime_voice=os.getenv("OPENAI_REALTIME_VOICE", "cedar"),
            openai_transcription_model=os.getenv("OPENAI_TRANSCRIPTION_MODEL", "gpt-4o-mini-transcribe"),
            realtime_provider=os.getenv("REALTIME_PROVIDER", "auto").strip().lower() or "auto",
            voice_stt_expected_text=os.getenv("VOICE_STT_EXPECTED_TEXT", "").strip(),
            stepfun_api_key=os.getenv("STEPFUN_API_KEY", os.getenv("stepfun_api_key", "")).strip(),
            stepfun_realtime_url=os.getenv(
                "STEPFUN_REALTIME_URL", "wss://api.stepfun.com/v1/realtime"
            ).rstrip("/"),
            stepfun_realtime_model=os.getenv("STEPFUN_REALTIME_MODEL", "stepaudio-2.5-realtime").strip(),
            stepfun_realtime_voice=os.getenv("STEPFUN_REALTIME_VOICE", "linjiajiejie").strip(),
            local_voice_base_url=os.getenv(
                "LOCAL_VOICE_BASE_URL", "http://voice.local:8790/v1"
            ).rstrip("/"),
            max_audio_download_mb=_int("MAX_AUDIO_DOWNLOAD_MB", 256),
            podcast_feeds=_csv("PODCAST_FEEDS") or DEFAULT_PODCAST_FEEDS,
            ntfy_url=os.getenv("NTFY_URL", ""),
            public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8787").rstrip("/"),
            vercel_publish_url=os.getenv("VERCEL_PUBLISH_URL", "").rstrip("/"),
            vercel_upload_secret=os.getenv("VERCEL_UPLOAD_SECRET", ""),
            workingsets_config_path=_optional_path("WORKINGSETS_CONFIG_PATH"),
            workingset_active=os.getenv("WORKINGSET_ACTIVE", "deepseek-prod").strip() or "deepseek-prod",
            workingset_execution_mode=os.getenv("WORKINGSET_EXECUTION_MODE", "disabled").strip().lower(),
            workingset_gateway_url=os.getenv("WORKINGSET_GATEWAY_URL", "").rstrip("/"),
            node_agent_timeout_seconds=max(1.0, _float("NODE_AGENT_TIMEOUT_SECONDS", 8.0)),
        )


settings = Settings.from_env()
