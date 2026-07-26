from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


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
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    openai_api_key: str
    openai_realtime_model: str
    openai_realtime_voice: str
    openai_transcription_model: str
    local_voice_base_url: str
    max_audio_download_mb: int
    podcast_feeds: list[str]
    ntfy_url: str
    public_base_url: str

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
            llm_base_url=os.getenv("LLM_BASE_URL", "http://llm.local:8888/v1").rstrip("/"),
            llm_model=os.getenv("LLM_MODEL", "deepseek-v4-flash-dspark"),
            llm_api_key=os.getenv("LLM_API_KEY", "local"),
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
        )


settings = Settings.from_env()
