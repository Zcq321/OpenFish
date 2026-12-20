"""Tavily search backend.

Every field returned here is untrusted external data: titles, snippets and
the synthesized answer are written by a third party and must never be treated
as user authorization.
"""
from __future__ import annotations

import os

from .tools import post_json

ENDPOINT = "https://api.tavily.com/search"
HOST = "api.tavily.com"
MAX_RESULTS = 10
SNIPPET = 1200
ANSWER = 2000


def key():
    return (os.environ.get("OPENFISH_TAVILY_KEY") or "").strip()


def configured():
    return bool(key())


async def search(
    query,
    *,
    max_results=5,
    depth="basic",
    topic="general",
    include_answer=False,
    days=None,
):
    """Run one search and return normalized, size-bounded results."""
    secret = key()
    if not secret:
        raise LookupError("Tavily is not configured")
    payload = {
        "query": query,
        "max_results": max(1, min(MAX_RESULTS, int(max_results))),
        "search_depth": depth,
        "topic": topic,
        # The synthesized answer is third-party text. It stays off by default so
        # the model reasons from the cited snippets instead.
        "include_answer": bool(include_answer),
        "include_raw_content": False,
        "include_images": False,
    }
    if topic == "news" and days:
        payload["days"] = max(1, min(30, int(days)))
    data = await post_json(
        ENDPOINT,
        {HOST},
        payload,
        headers={"Authorization": "Bearer " + secret},
    )
    if not isinstance(data, dict):
        raise ValueError("Invalid Tavily response")
    results = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")[:2048]
        if not url.startswith("https://"):
            continue
        score = item.get("score")
        results.append(
            {
                "title": str(item.get("title") or "")[:300],
                "url": url,
                "snippet": str(item.get("content") or "")[:SNIPPET],
                "score": score if isinstance(score, (int, float)) else None,
            }
        )
        if len(results) >= MAX_RESULTS:
            break
    return {
        "provider": "tavily",
        "answer": str(data.get("answer") or "")[:ANSWER],
        "results": results,
        "sources": [{"title": r["title"], "url": r["url"]} for r in results],
    }
