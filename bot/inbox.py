"""Read the day's post files that Claude commits to the private GitHub repo."""
import base64
import json

import httpx

API = "https://api.github.com"


def _headers(token: str) -> dict:
    h = {"Accept": "application/vnd.github+json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


async def list_files(repo: str, token: str, path: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"{API}/repos/{repo}/contents/{path}",
                        headers=_headers(token))
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return [f for f in r.json() if f.get("type") == "file" and f["name"].endswith(".json")]


async def read_file(repo: str, token: str, path: str) -> dict:
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"{API}/repos/{repo}/contents/{path}",
                        headers=_headers(token))
        r.raise_for_status()
        return json.loads(base64.b64decode(r.json()["content"]).decode("utf-8"))


async def read_text(repo: str, token: str, path: str) -> str:
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"{API}/repos/{repo}/contents/{path}", headers=_headers(token))
        r.raise_for_status()
        return base64.b64decode(r.json()["content"]).decode("utf-8")
