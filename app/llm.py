from __future__ import annotations

import json
import re
from typing import Any

import httpx

from .config import AIEndpoint, settings


def extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else text
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("LLM response did not contain JSON")
        value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("LLM response JSON must be an object")
    return value


async def chat_completion(
    endpoint: AIEndpoint,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
    temperature: float | None = None,
) -> str:
    headers = {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}
    payload: dict[str, Any] = {
        "model": endpoint.model,
        "messages": messages,
    }
    token_field = "max_completion_tokens" if endpoint.provider == "minimax" else "max_tokens"
    payload[token_field] = max_tokens
    if temperature is not None:
        payload["temperature"] = temperature
    async with httpx.AsyncClient(
        trust_env=False, timeout=httpx.Timeout(300, connect=10)
    ) as client:
        response = await client.post(
            f"{endpoint.base_url}/chat/completions", headers=headers, json=payload
        )
        response.raise_for_status()
    content = str(response.json()["choices"][0]["message"]["content"]).strip()
    return re.sub(r"<think>.*?</think>\s*", "", content, flags=re.DOTALL).strip()


async def rank_episodes(
    candidates: list[dict[str, Any]], preferences: str, feedback: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    compact = []
    for episode in candidates:
        compact.append(
            {
                "episode_id": episode["id"],
                "podcast": episode["podcast_title"],
                "title": episode["title"],
                "duration_minutes": round((episode["duration_seconds"] or 0) / 60, 1),
                "published_at": episode["published_at"],
                "show_notes": (episode["description"] or "")[:2400],
                "transcript_excerpt": (episode["transcript"] or "")[:8000],
            }
        )
    messages = [
        {
            "role": "system",
            "content": (
                "你是严谨的播客策展人。根据用户偏好、收听反馈和内容本身选择通勤播客。"
                "不能仅凭标题判断；有 transcript_excerpt 时必须利用内容。"
                "只返回 JSON 对象，不要 Markdown。格式："
                '{"recommendations":[{"episode_id":1,"score":0.92,'
                '"reason":"两句具体中文理由","highlights":["要点1","要点2"]}]}。'
                f"最多返回 {settings.recommendation_count} 个；score 在 0 到 1；不要返回不存在的 episode_id。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {"preferences": preferences, "recent_feedback": feedback, "candidates": compact},
                ensure_ascii=False,
            ),
        },
    ]
    content = await chat_completion(
        settings.preprocess_ai, messages, temperature=0.2, max_tokens=1800
    )
    value = extract_json(content)
    recommendations = value.get("recommendations", [])
    if not isinstance(recommendations, list):
        raise ValueError("LLM recommendations must be a list")
    return [item for item in recommendations if isinstance(item, dict)]


async def chapterize_transcript(
    transcript: str, title: str, duration_seconds: int | None
) -> list[dict[str, Any]]:
    messages = [
        {
            "role": "system",
            "content": (
                "你是播客章节编辑。按照真实话题转折划分语义章节，类似 YouTube Chapters，"
                "不要按固定时长机械切割。每章给出准确起始秒数、简短中文标题和一句中文总结。"
                "相邻章节通常至少间隔 90 秒；保留开场、核心话题切换和结尾，避免过度分段。"
                "只返回 JSON："
                '{"chapters":[{"start_seconds":0,"title":"开场","summary":"本章内容概述"}]}。'
                "start_seconds 必须来自逐字稿已有时间戳，按时间升序。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "episode_title": title,
                    "duration_seconds": duration_seconds,
                    "timestamped_transcript": transcript,
                },
                ensure_ascii=False,
            ),
        },
    ]
    content = await chat_completion(
        settings.preprocess_ai, messages, temperature=0.15, max_tokens=4000
    )
    value = extract_json(content)
    chapters = value.get("chapters", [])
    if not isinstance(chapters, list):
        raise ValueError("LLM chapters must be a list")
    return [chapter for chapter in chapters if isinstance(chapter, dict)]
