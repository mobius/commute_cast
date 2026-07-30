from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


AI_PROVIDER_DEFAULTS = {
    "openai": ("https://api.openai.com/v1", "gpt-4.1-mini"),
    "deepseek": ("https://api.deepseek.com/v1", "deepseek-v4-flash"),
    "minimax": ("https://api.minimaxi.com/v1", "MiniMax-M2.7"),
    "openrouter": ("https://openrouter.ai/api/v1", "openai/gpt-4.1-mini"),
}


@dataclass(frozen=True)
class AIEndpoint:
    provider: str
    base_url: str
    model: str
    api_key: str


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _csv(name: str) -> list[str]:
    return [item.strip() for item in os.getenv(name, "").split(",") if item.strip()]


def _ai_endpoint(prefix: str, legacy: AIEndpoint) -> AIEndpoint:
    provider = os.getenv(f"{prefix}_PROVIDER", legacy.provider).strip().lower() or legacy.provider
    default_base, default_model = AI_PROVIDER_DEFAULTS.get(
        provider, (legacy.base_url, legacy.model)
    )
    return AIEndpoint(
        provider=provider,
        base_url=os.getenv(f"{prefix}_BASE_URL", default_base).rstrip("/"),
        model=os.getenv(f"{prefix}_MODEL", default_model),
        api_key=os.getenv(
            f"{prefix}_API_KEY", legacy.api_key if provider == legacy.provider else ""
        ),
    )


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
    preprocess_ai: AIEndpoint
    playback_ai: AIEndpoint
    openai_api_key: str
    openai_realtime_model: str
    openai_realtime_voice: str
    openai_transcription_model: str
    local_voice_base_url: str
    max_audio_download_mb: int
    podcast_feeds: list[str]
    ntfy_url: str
    public_base_url: str
    vercel_publish_url: str
    vercel_upload_secret: str

    @classmethod
    def from_env(cls) -> "Settings":
        legacy_ai = AIEndpoint(
            provider="local",
            base_url=os.getenv("LLM_BASE_URL", "http://llm.local:8888/v1").rstrip("/"),
            model=os.getenv("LLM_MODEL", "deepseek-v4-flash-dspark"),
            api_key=os.getenv("LLM_API_KEY", "local"),
        )
        return cls(
            database_path=Path(os.getenv("DATABASE_PATH", "data/commute-cast.db")),
            timezone=os.getenv("APP_TIMEZONE", "Asia/Shanghai"),
            daily_hour=_int("DAILY_HOUR", 8),
            daily_minute=_int("DAILY_MINUTE", 0),
            max_episode_minutes=_int("MAX_EPISODE_MINUTES", 30),
            recommendation_count=_int("RECOMMENDATION_COUNT", 5),
            candidate_lookback_days=_int("CANDIDATE_LOOKBACK_DAYS", 14),
            analysis_retention_days=max(1, _int("ANALYSIS_RETENTION_DAYS", 10)),
            llm_base_url=legacy_ai.base_url,
            llm_model=legacy_ai.model,
            llm_api_key=legacy_ai.api_key,
            preprocess_ai=_ai_endpoint("PREPROCESS_AI", legacy_ai),
            playback_ai=_ai_endpoint("PLAYBACK_AI", legacy_ai),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            openai_realtime_model=os.getenv("OPENAI_REALTIME_MODEL", "gpt-realtime"),
            openai_realtime_voice=os.getenv("OPENAI_REALTIME_VOICE", "cedar"),
            openai_transcription_model=os.getenv("OPENAI_TRANSCRIPTION_MODEL", "gpt-4o-mini-transcribe"),
            local_voice_base_url=os.getenv(
                "LOCAL_VOICE_BASE_URL", "http://voice.local:8790/v1"
            ).rstrip("/"),
            max_audio_download_mb=_int("MAX_AUDIO_DOWNLOAD_MB", 256),
            podcast_feeds=_csv("PODCAST_FEEDS") or DEFAULT_PODCAST_FEEDS,
            ntfy_url=os.getenv("NTFY_URL", ""),
            public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8787").rstrip("/"),
            vercel_publish_url=os.getenv("VERCEL_PUBLISH_URL", "").rstrip("/"),
            vercel_upload_secret=os.getenv("VERCEL_UPLOAD_SECRET", ""),
        )


settings = Settings.from_env()
