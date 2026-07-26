from __future__ import annotations

import calendar
import html
import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

import feedparser
import httpx


TAG_RE = re.compile(r"<[^>]+>")
TIME_RE = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?")


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", html.unescape(TAG_RE.sub(" ", value))).strip()


def normalize_audio_url(url: str) -> str:
    """Unwrap legacy Anchor enclosure URLs that embed the actual media URL."""
    marker = "/https%3A%2F%2F"
    if "anchor.fm/" in url and marker in url:
        embedded = unquote("https%3A%2F%2F" + url.split(marker, 1)[1])
        if embedded.startswith("https://"):
            return embedded
    return url


def parse_duration(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    if len(numbers) == 3:
        return numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
    if len(numbers) == 2:
        return numbers[0] * 60 + numbers[1]
    return None


def _published_iso(entry: Any) -> str | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime.fromtimestamp(calendar.timegm(parsed), tz=UTC).isoformat()


def _transcript_urls(xml_bytes: bytes) -> dict[str, str]:
    """Map item GUID/title to Podcasting 2.0 transcript URL."""
    result: dict[str, str] = {}
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return result
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1] != "item":
            continue
        guid = ""
        title = ""
        transcript_url = ""
        for child in item:
            local = child.tag.rsplit("}", 1)[-1]
            if local == "guid" and child.text:
                guid = child.text.strip()
            elif local == "title" and child.text:
                title = child.text.strip()
            elif local == "transcript":
                transcript_url = child.attrib.get("url", "").strip()
        if transcript_url:
            if guid:
                result[guid] = transcript_url
            if title:
                result[title] = transcript_url
    return result


async def fetch_feed(feed_url: str, client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await client.get(feed_url, follow_redirects=True, timeout=25)
    response.raise_for_status()
    raw = response.content
    parsed = feedparser.parse(raw)
    if parsed.bozo and not parsed.entries:
        raise ValueError(f"Invalid RSS feed: {feed_url}")
    transcript_urls = _transcript_urls(raw)
    podcast_title = clean_text(parsed.feed.get("title")) or feed_url
    feed_image = parsed.feed.get("image", {}).get("href", "") if parsed.feed.get("image") else ""
    episodes: list[dict[str, Any]] = []
    for entry in parsed.entries:
        audio_url = ""
        for enclosure in entry.get("enclosures", []):
            if str(enclosure.get("type", "")).startswith("audio/") or not audio_url:
                audio_url = enclosure.get("href", "")
            if str(enclosure.get("type", "")).startswith("audio/"):
                break
        if not audio_url:
            continue
        title = clean_text(entry.get("title")) or "Untitled episode"
        guid = str(entry.get("id") or entry.get("guid") or entry.get("link") or audio_url)
        image = entry.get("image", {}).get("href", "") if entry.get("image") else feed_image
        episodes.append(
            {
                "feed_url": feed_url,
                "guid": guid,
                "podcast_title": podcast_title,
                "title": title,
                "description": clean_text(entry.get("summary") or entry.get("description")),
                "audio_url": normalize_audio_url(audio_url),
                "link": entry.get("link", ""),
                "image_url": image,
                "published_at": _published_iso(entry),
                "duration_seconds": parse_duration(entry.get("itunes_duration")),
                "transcript_url": transcript_urls.get(guid, transcript_urls.get(title, "")),
            }
        )
    return episodes


def upsert_episodes(conn: sqlite3.Connection, episodes: list[dict[str, Any]]) -> int:
    count = 0
    for episode in episodes:
        conn.execute(
            """
            INSERT INTO episodes(
              feed_url, guid, podcast_title, title, description, audio_url, link,
              image_url, published_at, duration_seconds, transcript_url
            ) VALUES(:feed_url, :guid, :podcast_title, :title, :description, :audio_url,
                     :link, :image_url, :published_at, :duration_seconds, :transcript_url)
            ON CONFLICT(feed_url, guid) DO UPDATE SET
              podcast_title=excluded.podcast_title,
              title=excluded.title,
              description=excluded.description,
              audio_url=excluded.audio_url,
              link=excluded.link,
              image_url=excluded.image_url,
              published_at=excluded.published_at,
              duration_seconds=excluded.duration_seconds,
              transcript_url=CASE WHEN excluded.transcript_url != '' THEN excluded.transcript_url ELSE episodes.transcript_url END
            """,
            episode,
        )
        count += 1
    return count


def _time_to_seconds(value: str) -> float:
    match = TIME_RE.search(value)
    if not match:
        return 0
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    millis = int((match.group(4) or "0").ljust(3, "0"))
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def normalize_transcript(body: str) -> str:
    """Convert VTT/SRT/plain transcripts to compact, timestamped text."""
    lines = [line.strip() for line in body.replace("\ufeff", "").splitlines()]
    output: list[str] = []
    pending_time: float | None = None
    for line in lines:
        if not line or line in {"WEBVTT", "NOTE"} or line.isdigit():
            continue
        if "-->" in line:
            pending_time = _time_to_seconds(line.split("-->", 1)[0])
            continue
        cleaned = clean_text(re.sub(r"<v [^>]+>", "", line))
        if not cleaned:
            continue
        if pending_time is not None:
            minute, second = divmod(int(pending_time), 60)
            output.append(f"[{minute:02d}:{second:02d}] {cleaned}")
            pending_time = None
        elif not output or output[-1] != cleaned:
            output.append(cleaned)
    return "\n".join(output)


async def fetch_transcript(url: str, client: httpx.AsyncClient) -> str:
    response = await client.get(url, follow_redirects=True, timeout=30)
    response.raise_for_status()
    content_type = response.headers.get("content-type", "")
    if "json" in content_type or url.lower().endswith(".json"):
        payload = response.json()
        segments = payload.get("segments", payload) if isinstance(payload, dict) else payload
        if isinstance(segments, list):
            lines = []
            for segment in segments:
                if not isinstance(segment, dict):
                    continue
                text = clean_text(str(segment.get("body") or segment.get("text") or ""))
                start = float(segment.get("startTime", segment.get("start", 0)) or 0)
                minute, second = divmod(int(start), 60)
                if text:
                    lines.append(f"[{minute:02d}:{second:02d}] {text}")
            return "\n".join(lines)
    return normalize_transcript(response.text)
