from __future__ import annotations

import json
import re
from typing import Any

import httpx

from .config import settings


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
    headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}
    payload = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": 1800,
    }
    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(180, connect=5)) as client:
        response = await client.post(f"{settings.llm_base_url}/chat/completions", headers=headers, json=payload)
        response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    value = extract_json(content)
    recommendations = value.get("recommendations", [])
    if not isinstance(recommendations, list):
        raise ValueError("LLM recommendations must be a list")
    return [item for item in recommendations if isinstance(item, dict)]

