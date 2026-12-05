"""Web search helpers: Tavily (search + extract) and Serper (owner: Naman).

Search results are DATA. Callers index into the returned list; URLs, titles and dates are copied from here by
code, never by an LLM. Missing keys or outages raise SEARCH_UNAVAILABLE with a user-safe message.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

import httpx
from pydantic import BaseModel

import net
import settings
from contracts import ColdProofError, Stage

log = logging.getLogger("coldproof.search")

TAVILY = "https://api.tavily.com"
SERPER = "https://google.serper.dev/search"


class WebResult(BaseModel):
    title: str = ""
    url: str
    snippet: str = ""
    published: Optional[date] = None


def _unavailable(stage: Stage, what: str) -> ColdProofError:
    return ColdProofError(stage, "SEARCH_UNAVAILABLE", f"{what} search isn't available right now. Try again shortly.",
                          retryable=True)


def parse_date(value: Any) -> Optional[date]:
    """Tavily gives RFC-2822 or ISO dates; anything unreadable is None (treated as 'unknown')."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
        return (dt.astimezone(timezone.utc) if dt.tzinfo else dt).date()
    except (TypeError, ValueError):
        return None


async def tavily_search(query: str, *, stage: Stage = "role", topic: str = "general", max_results: int = 8,
                        days: Optional[int] = None) -> list[WebResult]:
    key = settings.env_str("TAVILY_API_KEY")
    if not key:
        raise _unavailable(stage, "Web")
    payload: dict[str, Any] = {"query": query[:380], "topic": topic, "max_results": max_results,
                               "search_depth": "basic"}
    if days is not None and topic == "news":
        payload["days"] = days
    async with net.client(20.0) as c:
        try:
            r = await net.request(c, "POST", f"{TAVILY}/search", json=payload,
                                  headers={"Authorization": f"Bearer {key}"})
        except (httpx.HTTPError, OSError) as exc:
            raise _unavailable(stage, "Web") from exc
    if r.status_code != 200:
        log.warning("tavily search error", extra={"status": r.status_code})
        raise _unavailable(stage, "Web")
    out: list[WebResult] = []
    for item in r.json().get("results") or []:
        if isinstance(item.get("url"), str) and item["url"].startswith("http"):
            out.append(WebResult(title=str(item.get("title") or ""), url=item["url"],
                                 snippet=str(item.get("content") or ""), published=parse_date(item.get("published_date"))))
    return out


async def tavily_extract(urls: list[str], *, stage: Stage = "email") -> dict[str, str]:
    """url -> raw page text for the URLs Tavily could read. Never called for linkedin.com."""
    urls = [u for u in urls if "linkedin.com" not in u.lower()][:5]
    key = settings.env_str("TAVILY_API_KEY")
    if not urls:
        return {}
    if not key:
        raise _unavailable(stage, "Web")
    async with net.client(25.0) as c:
        try:
            r = await net.request(c, "POST", f"{TAVILY}/extract", json={"urls": urls},
                                  headers={"Authorization": f"Bearer {key}"})
        except (httpx.HTTPError, OSError) as exc:
            raise _unavailable(stage, "Web") from exc
    if r.status_code != 200:
        log.warning("tavily extract error", extra={"status": r.status_code})
        return {}
    return {x["url"]: x["raw_content"] for x in r.json().get("results") or []
            if isinstance(x.get("url"), str) and x.get("raw_content")}


async def serper_search(query: str, *, num: int = 10) -> list[WebResult]:
    """Google results via Serper: title, link, snippet only."""
    key = settings.env_str("SERPER_API_KEY")
    if not key:
        raise _unavailable("people", "People")
    async with net.client(20.0) as c:
        try:
            r = await net.request(c, "POST", SERPER, json={"q": query[:300], "num": num},
                                  headers={"X-API-KEY": key})
        except (httpx.HTTPError, OSError) as exc:
            raise _unavailable("people", "People") from exc
    if r.status_code != 200:
        log.warning("serper error", extra={"status": r.status_code})
        raise _unavailable("people", "People")
    return [WebResult(title=str(i.get("title") or ""), url=i["link"], snippet=str(i.get("snippet") or ""))
            for i in r.json().get("organic") or [] if isinstance(i.get("link"), str)]


# ---------- domains ----------
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}


def registrable_domain(host_or_url: str) -> str:
    host = re.sub(r"^[a-z]+://", "", host_or_url.strip().lower()).split("/")[0].split("?")[0].split(":")[0]
    host = host.removeprefix("www.")
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])
