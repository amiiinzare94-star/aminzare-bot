"""Optional AI writer through any OpenAI-compatible API (OpenRouter by default)."""
import calendar
import json
import re
import time

import feedparser
import httpx


class LLM:
    def __init__(self, api_key: str, base_url: str, model: str):
        self.api_key, self.base_url, self.model = api_key, base_url.rstrip("/"), model

    async def chat(self, system: str, user: str, temperature: float = 0.7, max_tokens: int = 4000) -> str:
        async with httpx.AsyncClient(timeout=180) as c:
            r = await c.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}",
                         "HTTP-Referer": "https://t.me/AminZare_Ai", "X-Title": "AminZare Bot"},
                json={"model": self.model, "temperature": temperature, "max_tokens": max_tokens,
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": user}]},
            )
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip()


def extract_json(text: str):
    """Pull the first JSON object/array out of a model reply."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M)
    start = min([i for i in (text.find("{"), text.find("[")) if i != -1], default=-1)
    if start == -1:
        raise ValueError("no JSON in reply")
    end = max(text.rfind("}"), text.rfind("]"))
    return json.loads(text[start:end + 1])


async def fetch_news(feeds: list[str], hours: int = 48, limit: int = 25) -> list[dict]:
    items = []
    async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0 (AminZareBot)"}) as c:
        for url in feeds:
            try:
                r = await c.get(url)
                d = feedparser.parse(r.content)
            except Exception:
                continue
            for e in d.entries[:15]:
                t = e.get("published_parsed") or e.get("updated_parsed")
                ts = calendar.timegm(t) if t else 0
                if ts and time.time() - ts > hours * 3600:
                    continue
                items.append({
                    "title": e.get("title", ""),
                    "link": e.get("link", ""),
                    "summary": re.sub(r"<[^>]+>", "", e.get("summary", ""))[:400],
                    "source": d.feed.get("title", url),
                    "ts": ts,
                })
    items.sort(key=lambda x: x["ts"], reverse=True)
    return items[:limit]
